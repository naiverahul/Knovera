# Knovera (Orflax Stockflow)

Factory accounting + inventory. Django monolith, Postgres on the factory box, Aurora for DR only.

**Docs:** [Readme_files/README.md](Readme_files/README.md)

| File | What |
| --- | --- |
| [Readme_files/README.md](Readme_files/README.md) | Run, API, backups, env |
| [Readme_files/SPEC.md](Readme_files/SPEC.md) | Product rules (entry + dispatch) |
| [Readme_files/FEATURES.md](Readme_files/FEATURES.md) | Modules, screens, numbering |
| [Readme_files/SCREENS.md](Readme_files/SCREENS.md) | Every webapp page (URL, grant, what) |
| [Readme_files/DESIGN.md](Readme_files/DESIGN.md) | Clay + Intercom design system |
| [Readme_files/PLAN.md](Readme_files/PLAN.md) | Architecture and decisions |
| [Readme_files/deploy.md](Readme_files/deploy.md) | CI, `dev` → `main`, instance, DR |
| [Readme_files/CONTEXT.md](Readme_files/CONTEXT.md) | Handoff / code map |
| [Readme_files/COMPANY_BRAIN.md](Readme_files/COMPANY_BRAIN.md) | Company brain problem statement |
| [Readme_files/BUY.md](Readme_files/BUY.md) | Hardware for first station |
| [Readme_files/EINVOICE_PLAN.md](Readme_files/EINVOICE_PLAN.md) | GSTZen / bulk JSON |
| [Readme_files/STRIX_SECURITY_REPORT.md](Readme_files/STRIX_SECURITY_REPORT.md) | Pentest + remediations |

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
./.venv/bin/python -m playwright install chromium   # PDF engine
./.venv/bin/python manage.py migrate
./.venv/bin/python manage.py runserver
```

Printing: any page becomes a PDF with `?format=pdf` (add `&landscape=1` for wide
reports). Print buttons open that PDF, and every sheet carries the Knovera
watermark and credit line. See [Readme_files/PRINTING.md](Readme_files/PRINTING.md).
