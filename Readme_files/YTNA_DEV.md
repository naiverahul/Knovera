# YTNA_DEV — **retired** as a separate GitHub repo

Dev code now lives on **Knovera** branch **`dev`**.

Full deploy / retarget / everyday pull: **[deploy-dev.md](deploy-dev.md)**

Prod stays on Knovera `main` at `/` (see [deploy.md](deploy.md)).

Dev URL (unchanged): **http://13.233.158.116/ytna_dev/**

## What changed

| Before | After |
| --- | --- |
| GitHub `naiverahul/YTNA_DEV` `main` | GitHub `naiverahul/Knovera` `dev` |
| Laptop remote `ytna-dev` | Laptop remote `origin` only; push `dev` |
| Box `git pull origin main` in `~/YTNA_DEV` | Box `git pull origin dev` (same dir) |

DB (`ytna_dev`), port `:8001`, nginx `/ytna_dev/`, and `ytna-dev.service` stay.

## One-time on the box

```bash
ssh -i /Users/admin/Stockflow.pem ubuntu@13.233.158.116
cd ~/YTNA_DEV
bash scripts/retarget_knovera_dev.sh
# or follow the manual block in deploy-dev.md if the script is not on disk yet
```

After verify, delete GitHub repo `YTNA_DEV` (irreversible) — steps in [deploy-dev.md](deploy-dev.md).
