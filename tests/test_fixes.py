import json
import os
import shutil

import pytest
from conftest import ROOT, make_plan, ref, rule

from tfguard import cli, fixes, hcl, terraform
from tfguard.plan import Plan
from tfguard.offline import for_version

TRICKY = '''# resource "a" "b" { not = "real" }
resource "a" "b" {
  text = "brace } and ${upper("x}\\"")} end" # note }
  doc  = <<-EOT
    } resource "z" "z" {
  EOT
  /* } */
  map = { K = "v", "Q" = 1 }
  inner {
    name = "one"
  }
}
'''


def test_parser_is_not_fooled_by_strings_comments_and_heredocs():
    block, = hcl.parse(TRICKY)
    assert block.labels == ["a", "b"]
    assert [i.name for i in block.items if isinstance(i, hcl.Attr)] == ["text", "doc", "map"]
    assert hcl.literal(TRICKY, block.attr("text")) is None


def test_edit_leaves_everything_else_alone():
    block, = hcl.parse(TRICKY)
    changed = hcl.set_attr(TRICKY, block.blocks("inner")[0], "name", '"two"')
    assert changed == TRICKY.replace('"one"', '"two"')
    assert hcl.remove_item(TRICKY, block.attr("map")) == TRICKY.replace('  map = { K = "v", "Q" = 1 }\n', "")


def test_one_line_block_and_crlf():
    text = 'variable "x" { default = "a" }\r\n'
    block, = hcl.parse(text)
    again, = hcl.parse(hcl.set_attr(text, block, "sensitive", "true"))
    assert [a.name for a in again.items] == ["default", "sensitive"]


def apply(folder, data, tmp_path):
    source = fixes.Source(folder)
    plan, findings, _, _ = cli.scan(data, source)
    copy = fixes.copy_source(folder, tmp_path / "out")
    for f in findings:
        fixes.apply(copy, plan, f, {}, set())
    return (tmp_path / "out/main.tf").read_text()


NSG = "azurerm_network_security_group.n"


def test_generated_rule_is_left_to_a_person(folder, tmp_path):
    text = f'resource "{NSG.split(".")[0]}" "n" {{\n  dynamic "security_rule" {{\n    for_each = var.rules\n    content {{}}\n  }}\n}}\n'
    src = folder(text)
    with pytest.raises(fixes.NoFix, match="generated"):
        apply(src, make_plan((NSG, {"name": "n", "security_rule": [rule()]}, {})), tmp_path)
    assert (tmp_path / "out/main.tf").read_text() == text


def test_fix_keeps_other_ports_open(folder, tmp_path):
    src = folder(f'resource "{NSG.split(".")[0]}" "n" {{\n  security_rule {{\n    name = "r"\n    destination_port_range = "20-443"\n  }}\n}}\n')
    out = apply(src, make_plan((NSG, {"name": "n", "security_rule": [rule(ports="20-443")]}, {})), tmp_path)
    assert 'destination_port_ranges = ["20-21", "23-443"]' in out and "destination_port_range " not in out


def test_new_variable_does_not_clash(folder, tmp_path):
    src = folder('variable "s_password" {}\nresource "azurerm_x" "s" {\n  password = "abcdef"\n}\n')
    out = apply(src, make_plan(("azurerm_x.s", {}, {"password": {"constant_value": "abcdef"}}),
                               variables={"s_password": {}}), tmp_path)
    assert "password = var.s_password_2" in out and "abcdef" not in out


def test_copy_refuses_a_folder_with_files(folder, tmp_path):
    src = folder("")
    with pytest.raises(FileExistsError):
        fixes.copy_source(src, src)


def test_references_through_modules():
    data = {"configuration": {"root_module": {"module_calls": {"m": {
        "source": "./m", "expressions": {"group": ref("azurerm_resource_group.g.name", "azurerm_resource_group.g")},
        "module": {"resources": [{"address": "azurerm_x.a", "mode": "managed", "type": "azurerm_x", "name": "a",
                                  "expressions": {"rg": ref("var.group")}}],
                   "outputs": {"id": {"expression": ref("azurerm_x.a.id", "azurerm_x.a")}}}}},
        "resources": [{"address": "azurerm_y.b", "mode": "managed", "type": "azurerm_y", "name": "b",
                       "expressions": {"x": ref("module.m.id", "module.m")}}]}}}
    plan = Plan(data)
    assert plan.refs("module.m.azurerm_x.a") == {"azurerm_resource_group.g"}
    assert plan.refs("azurerm_y.b") == {"module.m.azurerm_x.a"}


@pytest.mark.skipif(not (os.environ.get("TFGUARD_TERRAFORM") or shutil.which("terraform")), reason="needs Terraform")
def test_fix_command_end_to_end(tmp_path, capsys):
    source = ROOT / "examples/unsafe/06_postgres_open_with_password"
    before = {p: p.read_bytes() for p in source.rglob("*")}
    code = cli.main(["fix", "--dir", str(source), "--out", str(tmp_path / "out"), "--offline", "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert code == 0 and data["fixes"]["passed"] == data["fixes"]["tried"] == 2
    assert before == {p: p.read_bytes() for p in source.rglob("*")}
    assert not list((tmp_path / "out").rglob("*.tfplan"))


def test_placeholders_match_the_type_and_skip_given_values(folder, tmp_path, monkeypatch):
    monkeypatch.setenv("TF_VAR_from_env", "x")
    src = folder("".join(f'variable "{n}" {{ type = {t} }}\n' for n, t in (
        ("text", "string"), ("count_", "number"), ("flag", "bool"), ("items", "list( string )"),
        ("tags", "map(string)"), ("from_env", "string"), ("from_file", "string"))) + 'variable "untyped" {}\n')
    (tmp_path / "v.tfvars").write_text('from_file = "x"\n')
    assert terraform.missing_variables(src, [tmp_path / "v.tfvars"]) == {
        "text": "Offline-Dummy-1", "count_": "1", "flag": "false", "items": "[]", "tags": "{}",
        "untyped": "Offline-Dummy-1"}


def test_labels_without_quotes_are_parsed():
    block, = hcl.parse('resource azurerm_subnet main {\n  name = "a"\n}\n')
    assert (block.type, block.labels, block.attr("name").name) == ("resource", ["azurerm_subnet", "main"], "name")


def test_offline_settings_follow_the_provider_version():
    lock = 'provider "registry.terraform.io/hashicorp/azurerm" {\n  version     = "%s"\n}'
    assert for_version(lock % "3.117.1")["ARM_PROVIDER_ENHANCED_VALIDATION"] == "false"
    assert for_version(lock % "3.117.1")["ARM_RESOURCE_PROVIDER_REGISTRATIONS"] is None
    assert "ARM_RESOURCE_PROVIDER_REGISTRATIONS" not in for_version(lock % "4.20.0")
    assert for_version(lock % "4.20.0")["ARM_PROVIDER_ENHANCED_VALIDATION_LOCATIONS"] is None
    assert for_version(lock % "5.16.0") == for_version("") == {}


def test_missing_terraform_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("TFGUARD_TERRAFORM", raising=False)
    monkeypatch.setattr(terraform.shutil, "which", lambda _: None)
    with pytest.raises(terraform.TerraformError, match="not found"):
        terraform.binary()
