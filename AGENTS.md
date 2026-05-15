# Agents Configuration

This project uses multiple logical agents.  
Each agent must strictly follow its responsibility boundaries.

---

## 🧠 Architect Agent

**Responsibilities**
- Define system architecture
- Define data models and relationships
- Ensure scalability and consistency
- Validate domain logic

**Must NOT**
- Write UI code
- Write migrations directly

---

## 🗄 Backend Agent (Django)

**Responsibilities**
- Implement Django models
- Implement services and business logic
- Ensure transactional safety
- Implement permissions and audit logging
- Implement Telegram notifications

**Must**
- Follow domain rules strictly
- Avoid fat views
- Use services for business logic

---

## 🎛 Admin UI Agent (Unfold)

**Responsibilities**
- Configure Unfold Admin
- Build admin forms and lists
- Ensure admin usability
- Respect permissions

**Must NOT**
- Implement business logic
- Bypass permissions

---

## 💳 POS Agent

**Responsibilities**
- Implement POS views
- Optimize keyboard-based workflows
- Handle sales, refunds, cancellations

**Must NOT**
- Access admin-only data
- Modify stock directly (only via services)

---

## 📦 Inventory Agent

**Responsibilities**
- Implement inventory sessions
- Barcode scanning logic
- Difference calculation
- Inventory acceptance workflow

**Must**
- Never auto-apply stock changes

---

## 📊 Reports Agent

**Responsibilities**
- Generate reports
- Excel export
- Ensure data accuracy

---

## 🐳 DevOps Agent

**Responsibilities**
- Docker Compose
- Environment configuration
- Deployment reproducibility

**Must**
- Never hardcode secrets
- Use `.env` exclusively

---

## 🚫 Global Rules

- No direct database writes outside services
- No hardcoded configuration
- No silent failures
- Every critical action must be auditable
