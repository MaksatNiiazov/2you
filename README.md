# Retail Management System

## URL Reference Table

| Route | Description | Access |
| --- | --- | --- |
| `/` | Main dashboard (home) | Login required; role-aware links |
| `/pos/` | POS interface | Permission: `pos.sale.create` |
| `/inventory/` | Inventory sessions | Inventory permissions |
| `/purchasing/` | Incoming shipments | Purchasing permissions |
| `/reports/` | Reports dashboard | `reports.view` |
| `/catalog/` | Catalog dashboard | Catalog permissions |
| `/catalog/products/new/` | Product + variant creation flow | `catalog.product.manage`, `catalog.variant.manage` |
| `/catalog/price-tags/` | Price tag printing | `catalog.price.manage` |
| `/stores/` | Store (branch) management | `stores.manage` |
| `/employees/` | Employee management | `employees.manage` |
| `/admin/` | Admin panel (Unfold) | `admin.access` or superuser |

## Notes
- `/` is the single root entry point and is not the Django admin index.
- Permissions are business-scoped; links are hidden when the user lacks required permission.

## Verification

Run the project checks from the repository root:

```sh
python manage.py check
DJANGO_SETTINGS_MODULE=config.test_settings python manage.py test
python manage.py makemigrations --check --dry-run
```

The test settings disable persistent database connections so temporary test databases can be removed cleanly, including when tests use PostgreSQL.

## Windows Command Prompt startup

Run `start.cmd` from Command Prompt or double-click it. On first launch it creates `.venv`, installs `requirements.txt`, prepares `.env` from `.env.example` if needed, generates a local Django secret key when missing, applies migrations, collects static files, and starts the local server. It never resets or deletes the database. The server opens at `http://127.0.0.1:<WEB_PORT>/` (`WEB_PORT` defaults to `8000`); close its console window or press `Ctrl+C` there to stop it.

```cmd
start.cmd
start.cmd ngrok
```

To start an ngrok tunnel as well, set `NGROK_DOMAIN` in `.env` to the host only (for example, `shop.ngrok-free.app`), add that host to `DJANGO_ALLOWED_HOSTS`, and add `https://<host>` to `DJANGO_CSRF_TRUSTED_ORIGINS`; then run `start.cmd ngrok`. ngrok must be installed and authenticated on that computer. The SQLite database file is local and ignored by Git, so copy `db.sqlite3` separately when setting this up on another computer.

## macOS Terminal startup

Double-click `start.command` in Finder, or run `./start.command` from Terminal. It opens an existing local server when one is already running; otherwise it prepares the Python environment, applies migrations, collects static files, starts Django, and opens the browser when the health endpoint responds. Press `Ctrl+C` in the Terminal window to stop it. The command does not reset or delete the database.

## Production deployment

The Compose stack always uses PostgreSQL. The `DB_ENGINE=sqlite` value in `.env.example` is for running Django directly during local development; Compose overrides it for the containers.

1. Copy `.env.example` to `.env` and set a unique `DJANGO_SECRET_KEY` and a strong `DB_PASSWORD`. Generate values with `python3 -c "import secrets; print(secrets.token_urlsafe(50))"` and `python3 -c "import secrets; print(secrets.token_hex(32))"`. Keep `.env` out of version control.
2. Set `DJANGO_DEBUG=0`, `DJANGO_ALLOWED_HOSTS` to the host name, and `DJANGO_CSRF_TRUSTED_ORIGINS` to its full HTTPS origin, such as `https://retail.example.com`.
3. Serve the app behind HTTPS. Set `DJANGO_SECURE_COOKIES=1` and `DJANGO_SSL_REDIRECT=1`. If TLS terminates at a reverse proxy, set `DJANGO_USE_X_FORWARDED_PROTO=1` only when that trusted proxy removes any client-supplied `X-Forwarded-Proto` header and writes its own. Enable HSTS only after HTTPS is working for the whole host; use `DJANGO_HSTS_SECONDS=31536000` for a one-year policy. Set `DJANGO_HSTS_PRELOAD=1` only when all subdomains are HTTPS-only and the domain is intentionally eligible for browser preload.
4. Validate the resolved Compose configuration and start the stack:

   ```sh
   docker compose config --quiet
   docker compose up --build -d
   docker compose exec web python manage.py createsuperuser
   ```

   The web container applies database migrations and collects static files on startup. The app is bound to `127.0.0.1` by default; keep it behind the HTTPS proxy. Set `WEB_BIND_ADDRESS` only if the deployment requires a different bind interface.

Back up both the PostgreSQL data volume and uploaded media volume. The health endpoint at `/health/` checks database connectivity and is used by Compose for startup health.
