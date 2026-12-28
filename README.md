# tfguard

Checks a Terraform plan for five Azure mistakes, ranks them by how they combine, and proves its fixes by planning and scanning again.

```
Terraform plan → JSON → five checks → risk score → fix on a copy → scan again → pass or block
```

**[Try it in your browser](https://chehakmiglani.github.io/tfguard/)**. The page runs these checks locally and uploads nothing. Rebuild it with `python scripts/build_site.py OUT_FOLDER`.

## Use

Needs Python 3.11+ and Terraform.

```
pip install .
tfguard scan --dir examples/unsafe/09_public_db_with_owner --offline
tfguard fix  --dir examples/unsafe/09_public_db_with_owner --out fixed --offline
```

`--offline` plans without an Azure account: a stand-in login on your own machine hands Terraform a dummy token. It works for new resources. Configurations that read existing Azure resources (`data` blocks) need a real login, so leave the flag out.

To scan a plan you already have:

```
terraform show -json my.tfplan > plan.json
tfguard scan --plan plan.json --dir path/to/terraform
```

`--dir` is optional here. Without it, passwords in `locals` and in maps that mix text with variables are not found.

| Option | Meaning |
|---|---|
| `--fail-on 60` | Block at this score or above |
| `--format text\|markdown\|json` | Output format |
| `--var-file FILE` | Values for variables. With `--offline`, tfguard fills in placeholders, so this is only needed when a variable has its own rules, such as "must be an IP address" |
| `--explain` | Add explanations from Claude. Needs `pip install ".[explain]"` and `ant auth login` (or `ANTHROPIC_API_KEY`), ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart |

Exit codes: 0 pass, 1 blocked, 2 could not run. `fix` is judged on the fixed copy.

## The checks

| Check | Not reported when |
|---|---|
| Storage open to the public | the account overrides the container |
| SSH open to the whole internet | an earlier deny rule already blocks it |
| Database reachable from the internet | public access is off, or no wide firewall rule exists |
| Overly broad permissions | the role covers one resource, or is Contributor on one resource group |
| Password written in the code | the value only points to a secret, such as a Key Vault reference |

A setting that is only known after apply is listed under "Not checked", not silently passed.

## Risk score

Each finding has a base score that depends on context: SSH open on a machine with a public IP is 80, on an unused rule set 40. An open door is then joined with the leaked passwords and broad roles connected to it:

`combined = 1 − (1 − a)(1 − b)…`

A public database (75) that an Owner role also covers (70) scores 92. Findings are joined only when the plan shows a link. The base scores are judgement, not measured probabilities. They are in `tfguard/checks.py`.

## What the model does

With `--explain`, Claude rewrites findings in plain words. It receives resource names and the built-in summaries, never source code or secret values. It cannot change a score, a fix or the result.

## On pull requests

`.github/workflows/terraform-check.yml` scans `infra/` on every pull request and fails when the risk is too high. The findings appear in the run's summary, and the suggested fix in its log. `infra/` holds a small safe demo: replace it with your own Terraform, or change `TF_DIR`. To check another repository, add this to its `.github/workflows/`:

```yaml
name: terraform-check
on: pull_request
permissions:
  contents: read
jobs:
  tfguard:
    uses: chehakmiglani/tfguard/.github/workflows/terraform-check.yml@main
    with:
      directory: infra
      var_file: infra/check.tfvars   # optional, made-up values only
```

To stop a failing pull request from being merged, make `check` a required status check in the repository settings.

## Results

See [results/summary.md](results/summary.md). To reproduce:

```
python scripts/examples.py plans
python scripts/examples.py fixes
python scripts/measure.py          # set TFGUARD_CHECKOV to a Python with Checkov to compare
```

The same person wrote the examples and the checks, so a perfect score here shows the checks do what was intended. It does not predict results on other code. For that there is a second test.

### On code by other people

[Microsoft's Azure quickstarts](https://github.com/Azure/terraform) at commit `0206a46`, 154 folders, planned offline on GitHub's machines on 2026-12-28 (`results/outside.json`, `.github/workflows/outside.yml`):

| | First run | After fixing tfguard |
|---|---|---|
| Folders planned and scanned | 36 | 129 |
| Problems reported | 4 | 38, in 34 folders |
| Folders that would be blocked | 1 | 18 |

- All 38 were compared with the source and are real settings. 20 of them are low-risk advice (score 25) about a provider default.
- All 38 fixes passed the second scan, with no new problems.
- A run in between raised 3 false alarms, all in `101-app-service-app-deploy`: a connection string's name, its type, and a value without a password. They are fixed and tested, so the current count of 0 is not an untuned result.
- 25 folders were not planned. Most read existing Azure resources, which needs a real login. The rest no longer work with current providers or need specific input values.
- These are teaching samples, and often open on purpose. The risk is copying them into a real system.

## Limits

- Azure only, five checks. Checkov covers far more, so run both.
- A fix removes the risk, but it may also remove access something needs. Changing Owner to Reader will break a deployment that relied on it. Review the diff.
- A password that was committed stays in Git history. Change it as well.
- Passwords in `.tfvars` files are not checked.
- `--dir` needs local modules to be inside that folder.
- Planning runs code from the configuration. Do not plan untrusted code where secrets are available.
