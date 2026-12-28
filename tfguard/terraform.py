"""Run Terraform on a temporary copy, so the user's folder gets no new files."""
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import hcl
from .offline import for_version, offline_env

# The copy is planned with empty local state: a backend would need its own login.
OVERRIDE = 'terraform {\n  backend "local" {}\n}\n'


class TerraformError(Exception):
    pass


def binary():
    found = os.environ.get("TFGUARD_TERRAFORM") or shutil.which("terraform")
    if not found:
        raise TerraformError("terraform was not found. Install it, or set TFGUARD_TERRAFORM to its full path.")
    return found


def _run(args, folder, env, hide=()):
    result = subprocess.run([binary(), *args], cwd=folder, env=env, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        message = (result.stderr or result.stdout).strip()
        for value in hide:
            message = message.replace(value, "(hidden)")
        raise TerraformError(f"terraform {args[0]} failed:\n{message}")
    return result.stdout


def placeholder(type_):
    """A value of the right type. Offline nothing is created, so any value will do."""
    type_ = "".join(type_.split())
    if type_ in ("number", "bool"):
        return {"number": "1", "bool": "false"}[type_]
    if type_.startswith(("list(", "set(", "tuple(")):
        return "[]"
    return "{}" if type_.startswith("map(") else "Offline-Dummy-1"


def missing_variables(folder, var_files=()):
    """{name: placeholder} for root variables with no default and no value from anywhere else."""
    given, wanted = set(), {}
    for path in [*Path(folder).glob("*.auto.tfvars"), *Path(folder).glob("terraform.tfvars"), *map(Path, var_files)]:
        given |= {a.name for a in hcl.parse(path.read_text("utf-8-sig"))}
    for path in Path(folder).glob("*.tf"):
        text = path.read_text("utf-8-sig")
        for b in hcl.parse(text):
            if isinstance(b, hcl.Block) and b.type == "variable" and not b.attr("default"):
                if b.labels[0] not in given and f"TF_VAR_{b.labels[0]}" not in os.environ:
                    kind = b.attr("type")
                    wanted[b.labels[0]] = placeholder(text[kind.value_start:kind.value_end] if kind else "string")
    return wanted


@contextlib.contextmanager
def session(offline=False, data_dir=None):
    """Yield plan(folder, variables). Downloaded providers are shared between calls.

    Pass a data_dir that has already been initialised to skip `terraform init`.
    """
    with contextlib.ExitStack() as stack:
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="tfguard-", ignore_cleanup_errors=True)))
        extra = stack.enter_context(offline_env()) if offline else {}
        env = {**os.environ, **extra, "TF_IN_AUTOMATION": "1", "TF_INPUT": "0",
               "TF_DATA_DIR": str(Path(data_dir).resolve() if data_dir else temp / "data")}
        ready, count = {"done": bool(data_dir)}, iter(range(1000))

        def plan(folder, variables=None, var_files=()):
            work = temp / f"plan{next(count)}"
            shutil.copytree(folder, work, ignore=shutil.ignore_patterns(".terraform", "*.tfstate*", ".git", "*.tfplan"))
            (work / "tfguard_override.tf").write_text(OVERRIDE)
            values = dict(variables or {})
            hide = [v for v in values.values() if v]
            if offline:
                values = {**missing_variables(folder, var_files), **values}
            env_now = {**env, **{f"TF_VAR_{k}": v for k, v in values.items()}}
            if not ready["done"]:
                _run(["init", "-input=false", "-no-color"], work, env_now, hide)
                ready["done"], ready["lock"] = True, (work / ".terraform.lock.hcl")
            elif ready.get("lock") and ready["lock"].exists():
                shutil.copy(ready["lock"], work)
            lock = work / ".terraform.lock.hcl"
            if offline and lock.exists():
                env_now |= for_version(lock.read_text("utf-8"))
                env_now = {k: v for k, v in env_now.items() if v is not None}
            files = [f"-var-file={Path(f).resolve()}" for f in var_files]
            try:
                _run(["plan", "-input=false", "-no-color", "-lock=false", "-refresh=false", "-out=tfguard.tfplan",
                      *files], work, env_now, hide)
            except TerraformError as error:
                if offline and "Offline-Dummy-1" in str(error):
                    raise TerraformError(f"{error}\n\nA variable does not accept tfguard's placeholder value. "
                                         "Put made-up values in a file and pass it with --var-file.") from error
                raise
            return json.loads(_run(["show", "-json", "tfguard.tfplan"], work, env_now, hide))

        yield plan
