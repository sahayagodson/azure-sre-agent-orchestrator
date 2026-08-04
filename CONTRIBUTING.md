# Contributing

## Workflow

1. Create a branch from `main`.
2. Keep changes focused on one behavior or deployment concern.
3. Run the validation commands that apply to the touched area.
4. Open a pull request with a short summary, validation output, and any deployment impact.

## Validation

```powershell
python -m py_compile scripts\deploy_agents.py scripts\deploy_proxy.py scripts\create_connector.py
python scripts\deploy_agents.py --list
```

For proxy changes, also validate dependencies locally:

```powershell
python -m pip install -r proxy\requirements.txt
```

## Secrets and tenant data

Do not commit `.env`, generated deployment parameters, Azure access tokens, tenant-specific exports, private IP inventories, app registration reports, or support-ticket notes.

Use `values.example.env` for placeholder configuration and keep real values in local environment variables or deployment-time parameter files.
