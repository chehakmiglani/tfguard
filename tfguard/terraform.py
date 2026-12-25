"""Run Terraform on a temporary copy, so the user's folder gets no new files."""
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import hcl
from .offline import offline_env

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


def missing_variables(folder):
    """Root variables with neither a default nor a value from the environment or a tfvars file."""
    given, wanted = set(), []
    for path in [*Path(folder).glob("*.auto.tfvars"), *Path(folder).glob("terraform.tfvars")]:
        given |= {a.name for a in hcl.parse(path.read_text("utf-8-sig"))}
    for path in Path(folder).glob("*.tf"):
        for b in hcl.parse(path.read_text("utf-8-sig")):
            if isinstance(b, hcl.Block) and b.type == "variable" and not b.attr("default"):
                if b.labels[0] not in given and f"TF_VAR_{b.labels[0]}" not in os.environ:
                    wanted.append(b.labels[0])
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
            if offline:   # nothing gets created, so any value will do
                for name in missing_variables(folder):
                    values.setdefault(name, "Offline-Dummy-1")
            env_now = {**env, **{f"TF_VAR_{k}": v for k, v in values.items()}}
            hide = [v for v in values.values() if v]
            if not ready["done"]:
                _run(["init", "-input=false", "-no-color"], work, env_now, hide)
                ready["done"], ready["lock"] = True, (work / ".terraform.lock.hcl")
            elif ready.get("lock") and ready["lock"].exists():
                shutil.copy(ready["lock"], work)
            files = [f"-var-file={Path(f).resolve()}" for f in var_files]
            _run(["plan", "-input=false", "-no-color", "-lock=false", "-refresh=false", "-out=tfguard.tfplan", *files],
                 work, env_now, hide)
            return json.loads(_run(["show", "-json", "tfguard.tfplan"], work, env_now, hide))

        yield plan
