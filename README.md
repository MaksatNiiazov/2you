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
