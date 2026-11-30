# Ñequi — Arquitectura de Billetera Digital en AWS (COP)

Implementación de infraestructura como código (**Terraform**), pipeline **CI/CD con Security Gates (GitHub Actions)** y aplicación mínima en **FastAPI** para la billetera digital **Ñequi** en AWS.

> **Región:** `us-east-2` (Single-Region, Multi-AZ) · **Moneda:** Pesos Colombianos (`COP`, enteros exactos sin `float`) · **IaC:** Terraform modular · **CI/CD:** GitHub Actions (OIDC sin Access Keys)

---

## Diagramas de Arquitectura

* **Infraestructura AWS (por capas de seguridad):** [docs/architecture.drawio](docs/architecture.drawio) *(copia editable en raíz: [Arquitectura.drawio](Arquitectura.drawio))*
* **Pipeline CI/CD y Security Gates:** [docs/pipeline-cicd.drawio](docs/pipeline-cicd.drawio) *(copia editable en raíz: [Pipeline-CICD.drawio](Pipeline-CICD.drawio))*

---

## Cobertura de Capacidades Obligatorias

| Capacidad | Cómo se resuelve en Ñequi |
| :--- | :--- |
| **Alta Disponibilidad (HA)** | CloudFront global, S3, Cognito, ALB en 2 subnets públicas (2 AZs), ECS Fargate en 2 subnets privadas (2 AZs) con Application Auto Scaling + `availability_zone_rebalancing`, y DynamoDB activo-activo en 3 AZs. |
| **DRP / RPO / RTO** | Ante caída de AZ: **RPO = 0**, **RTO ≈ segundos** (ALB + ECS + DynamoDB 3 AZs). Ante desastre lógico: **DynamoDB PITR** continuo (**RPO ~1 s**) + reconstrucción completa determinística vía Terraform. |
| **Seguridad por Capas & OWASP Top 10** | Borde (WAF v2 + TLS 1.2/1.3) → Anti-bypass ALB (Prefix List + `X-Origin-Verify`) → Cómputo sin salida a internet (VPC Endpoints) → AuthN Cognito JWT RS256 local → AuthZ anti-BOLA/IDOR (`owner_id == sub`) → Pydantic `extra="forbid"` (anti-Mass Assignment) → IAM Least Privilege separado (`execution_role` ≠ `task_role`) → Motor de fraude (3 reglas COP) → Idempotencia ACID. |
| **Resiliencia** | ECS Deployment Circuit Breaker con rollback automático, health checks (`/api/health`) + graceful shutdown, timeouts y retries adaptativos en `boto3`, idempotencia atómica, PITR, y procesamiento asíncrono de alertas de fraude con **SQS DLQ**. |
| **Observabilidad (3 pilares)** | **Logs:** JSON estructurados en CloudWatch Logs (retención 14 días, sin PII/JWTs). **Métricas:** Dashboard + alarmas (`5xx`, latencia p95, `DLQ > 0`, picos `REJECTED_FRAUD` vía Metric Filters) + AWS Budget. **Trazas:** `X-Correlation-Id` propagado end-to-end (borde → FastAPI → DynamoDB → Lambda). |
| **Trazabilidad** | Ledger `nequi-transactions` **append-only** (sin permisos `UpdateItem`/`DeleteItem` en IAM), evidencia de fraude archivada en S3 versionado, **AWS CloudTrail** con `enable_log_file_validation = true` (cadena SHA-256 + firma RSA) y WAF Logging. |
| **Reproducibilidad (IaC + CI/CD)** | Terraform modular por capas, state remoto S3 con auto-bootstrap idempotente y `use_lockfile = true`, autenticación GitHub OIDC sin llaves estáticas, Security Gates (`ruff`, `pytest`, `Bandit`, `Trivy`) y workflow `destroy.yml`. |

---

## Decisiones Arquitectónicas por Capa (ADRs)

### Capa 1 — Borde, Frontend SPA e Identidad

* **Frontend en Amazon S3 Privado + CloudFront (OAC):**
  * *Elegido:* SPA estática en S3 bloqueado al público + CloudFront como único punto de entrada (`/*` → S3, `/api/*` → ALB, *Same-Origin* sin problemas de CORS).
  * *Descartado:* Frontend corriendo en ECS Fargate (cómputo 24/7 innecesario para archivos estáticos, sin CDN, y un ALB sin dominio propio no permite HTTPS con ACM).
* **TLS en el Borde (`TLSv1.2_2021` + `redirect-to-https`):**
  * *Elegido:* Política mínima TLS 1.2 con negociación automática de **TLS 1.3** y redirección forzada HTTP → HTTPS.
  * *Descartado:* TLS 1.0 y 1.1 (deprecados por RFC 8996, vulnerables a BEAST/POODLE y prohibidos en entornos financieros).
* **AWS WAF v2 en CloudFront:**
  * *Elegido:* Rate-based rule por IP, `AWSManagedRulesCommonRuleSet`, `AWSManagedRulesKnownBadInputsRuleSet` y validación perimetral de tamaño/`Content-Type` en `/api/*` (complementada con Pydantic estricto en FastAPI).
* **Autenticación con Amazon Cognito (User Pool):**
  * *Elegido:* Cognito gestionado ($0 Free Tier hasta 10k MAUs) con JWT RS256. Terraform obtiene las llaves públicas (JWKS) y las inyecta al contenedor para validación **100% offline/local (<1 ms)** sin requerir salida a internet desde las subnets privadas.
  * *Descartado:* Autenticación artesanal HS256 en FastAPI (mayor riesgo de vulnerabilidades, gestión manual de contraseñas y secretos simétricos).

### Capa 2 — Red VPC Multi-AZ y Cómputo

* **Cómputo en Amazon ECS con Fargate (Serverless Containers):**
  * *Elegido:* ECS Fargate en 2 subnets privadas (`us-east-2a` y `us-east-2b`) con Application Auto Scaling basado en CloudWatch y `availability_zone_rebalancing = "ENABLED"`.
  * *Descartado:* EC2 + ASG (gestión de OS y parches), Lambda + Mangum (se priorizó FastAPI nativo en contenedor y capas de red VPC explícitas con Security Groups encadenados).
* **Protección Anti-Bypass del ALB:**
  * *Elegido:* 1 ALB distribuido en 2 subnets públicas con Security Group restringido al **Managed Prefix List de CloudFront** (`origin-facing`) + Listener Rule que exige el header secreto `X-Origin-Verify` (`403 Forbidden` ante cualquier acceso directo al DNS del ALB).
* **Conectividad Privada sin Internet — VPC Endpoints vs. NAT Gateway:**
  * *Elegido:* **2 Gateway Endpoints ($0/mes, nivel VPC)** para `DynamoDB` y `S3` (este último permite descargar las capas Docker de ECR sin internet) + **3 Interface Endpoints (nivel subnet, 2 AZs = 6 ENIs)** para `ecr.api`, `ecr.dkr` y `logs`. Cero ruta `0.0.0.0/0` desde subnets privadas.
  * *Descartado:* 1 NAT Gateway (SPOF en 1 AZ y permite salida a internet), 2 NAT Gateways (~$66/mes, más costoso que los 3 Interface Endpoints y con menor aislamiento contra exfiltración), y ECS en subnets públicas con IP pública (rompe defensa en profundidad).
  * *Justificación:* No se requiere conexión a pasarela externa real (fuera de alcance) y, de integrarse IA, **Amazon Bedrock** soporta Interface VPC Endpoint privado.
* **IAM Least Privilege (Roles Separados):**
  * `ecs_execution_role`: exclusivo del agente ECS (pull de nuestro ECR + escritura en nuestro Log Group).
  * `ecs_task_role`: exclusivo del código FastAPI (acciones mínimas de DynamoDB restringidas a los ARNs exactos de las 3 tablas; sin `UpdateItem`/`DeleteItem` en `nequi-transactions`).

### Capa 3 — Datos ACID, Integridad Financiera y Alertas Asíncronas

* **Base de Datos — Amazon DynamoDB (Multi-table + PITR):**
  * *Elegido:* 3 tablas (`nequi-wallets`, `nequi-transactions` append-only + Streams, `nequi-idempotency` con TTL 24h), **`TransactWriteItems` (ACID 2PC)** con `ConditionExpression` (`balance_cop >= :amt`) y `ConsistentRead=True`. Da **RPO ≈ 0 / RTO ≈ 0** en 3 AZs, **PITR segundo a segundo (RPO ~1 s)**, **$0/mes Free Tier** y `terraform apply` en ~15 s.
  * *Descartado:* RDS PostgreSQL Multi-AZ (fuera de Free Tier ~$30–$40/mes, `apply` de ~10–15 min, RPO lógico ≤5 min, failover 60–120 s), Aurora PostgreSQL (costo alto) y Aurora DSQL (restricciones DDL para migraciones).
  * *Evolución en producción bancaria:* Para escenarios con reportería contable ad-hoc, conciliaciones complejas y `JOIN`s arbitrarios, evolucionaríamos a **arquitectura híbrida**: PostgreSQL/Aurora Multi-AZ como ledger contable + DynamoDB/Redis para idempotencia y ventanas de fraude (o DynamoDB Streams → S3/Athena).
* **Idempotencia Atómica:**
  * Header obligatorio `Idempotency-Key` en `cash-in`, `transfer` y `cash-out`. Clave compuesta `PK = <user_id>#<idempotency_key>` + `request_hash` (SHA-256) + TTL 24h, insertada **dentro del mismo `TransactWriteItems`** (reintento = misma respuesta; distinto payload = `409 Conflict`; elimina race conditions).
* **Motor de Detección de Fraude Pre-Aprobación (3 reglas en COP, configurables):**
  1. `RULE_MAX_TX_AMOUNT`: tope por transacción **$2.000.000 COP** → `403` + `REJECTED_FRAUD`.
  2. `RULE_WINDOW_AMOUNT_LIMIT`: acumulado saliente **$5.000.000 COP / 60 min** → `403` + `REJECTED_FRAUD`.
  3. `RULE_VELOCITY_ANOMALY`: velocidad máxima **5 operaciones / 60 s** → `429` + `REJECTED_FRAUD` (`flagged=true`).
* **Resiliencia Asíncrona de Alertas de Fraude ($0 Free Tier):**
  * *Elegido:* `DynamoDB Streams (filtro status == REJECTED_FRAUD)` → `Lambda fraud-processor` (fuera de VPC, evitando pagar un Interface Endpoint de SQS) → **Amazon SNS (`nequi-fraud-alerts`)** + **Amazon S3 (`nequi-audit-logs`)** + **Amazon SQS DLQ (`nequi-fraud-dlq`)** con alarma CloudWatch.
  * *Trade-off SNS vs. notificación a usuario final:* El topic SNS es **exclusivamente interno** (equipo de riesgo/SOC/operaciones). Nunca se suscriben usuarios finales a un topic SNS (broadcast + riesgo de fuga entre cuentas). En producción, avisar al propietario se hace **punto a punto (unicast)** vía **Amazon SES** o Push/SMS buscando el contacto de ese único `user_id` (descartado SES aquí porque exige verificación manual de correo/dominio).

### Capa 4 — Cifrado, Observabilidad y Trazabilidad

* **Cifrado en Reposo:**
  * *Elegido:* **AWS Managed / Owned Keys ($0/mes)** alineado al Free Tier.
  * *Evolución en producción:* **AWS KMS Customer Managed Keys (CMK)** con Key Policies estrictas, rotación anual automática y **Secrets Manager con rotación automática**.
* **Tracing Distribuido:**
  * *Elegido:* `X-Correlation-Id` propagado end-to-end en logs JSON (consultable en CloudWatch Logs Insights a **$0/mes**).
  * *Descartado:* AWS X-Ray con sidecar en ECS, ya que al no tener salida a internet requeriría un Interface VPC Endpoint adicional (`xray`, +$14.60/mes en 2 AZs). En producción se habilitaría X-Ray / OpenTelemetry.
* **Trazabilidad de Plataforma:**
  * **AWS CloudTrail** (Management Events, $0 el primer trail) hacia S3 versionado con **`enable_log_file_validation = true`** (digests SHA-256 encadenados + firma RSA para detectar cualquier alteración de logs).

### Capa 5 — IaC (Terraform) y CI/CD (GitHub Actions)

* **Autenticación OIDC:** GitHub Actions asume un IAM Role vía `sts:AssumeRoleWithWebIdentity` restringido al repositorio (cero `AWS_ACCESS_KEY_ID` estáticas).
* **Auto-bootstrap Idempotente:** El pipeline crea/valida automáticamente el bucket `tfstate` (con locking nativo S3 `use_lockfile = true`, Terraform ≥1.10) y el repo ECR antes del `docker push` y el `terraform apply` completo.
* **Separación de Security Gates (Shift-Left):**
  * **Bandit (SAST):** audita nuestro código Python buscando patrones inseguros.
  * **Trivy (SCA + IaC + Secrets + Container):** audita dependencias Python, archivos `.tf`, posibles secretos y CVEs `CRITICAL`/`HIGH` en la imagen Docker antes del push a ECR.

---

## Supuestos Asumidos y Cuestionamiento Crítico de Requisitos

### Supuestos
1. Despliegue **Single-Region (`us-east-2`)** acorde al alcance del PDF y a las restricciones de la nueva experiencia de AWS.
2. **Pasarela de pago simulada** en `cash-in` y `cash-out`; cumplimiento PCI-DSS y KYC fuera de alcance.
3. Sin compra de dominio propio: **CloudFront** provee HTTPS (TLS 1.2/1.3) en el borde (`*.cloudfront.net`); el tramo interno CloudFront → ALB corre en HTTP mitigado por Prefix List + header secreto `X-Origin-Verify`. En producción con Route 53 + ACM se habilita **HTTPS End-to-End**.

### Cuestionamiento Crítico (Trade-offs identificados en el enunciado)
1. **Tensión entre "Alta Disponibilidad Multi-AZ + Seguridad por Capas" y "Mantenerse en capa gratuita":**
   En AWS, combinar cómputo privado sin salida a internet (VPC Endpoints o NAT Gateway) y balanceo Multi-AZ (ALB + Fargate 2 AZs) **no puede costar exactamente $0/mes 24/7** — las alternativas $0 implican sacrificar HA (ej. RDS Single-AZ) o defensa en profundidad (ej. contenedores con IP pública). Nuestra decisión fue **no sacrificar seguridad ni HA**, controlar el costo con retención de logs de 14 días, DynamoDB/Cognito/CloudFront/Lambda/SQS/SNS/CloudTrail en Free Tier, **AWS Budgets**, y un workflow `destroy.yml` para mantener el gasto real de desarrollo/sustentación por debajo de **$5 USD** (cubierto por los $100 USD de crédito).
2. **Validación de entradas en el borde con CloudFront + ALB:**
   A diferencia de API Gateway REST API (que soporta JSON Schema Validation nativo en el borde), con CloudFront + ALB la validación en el borde se divide conscientemente en dos capas: **AWS WAF v2** bloquea en el borde payloads maliciosos, tamaño excesivo, rate-limit y `Content-Type` inválido, mientras **Pydantic v2 (`extra="forbid"`)** valida el contrato de negocio inmediatamente al ingresar a FastAPI.

---

## Estimación de Costo Mensual (`us-east-2`)

| Servicio | Configuración | Costo 24/7 (mes) | Costo real en 2 días (pruebas) |
| :--- | :--- | ---: | ---: |
| **Amazon DynamoDB** | 3 tablas On-Demand/Free Tier + PITR + Streams | ~$0.00 | ~$0.00 |
| **Amazon Cognito** | User Pool (<10,000 MAUs) | $0.00 | $0.00 |
| **Amazon CloudFront + S3** | SPA estática + OAC + S3 Audit/tfstate (<1 TB) | ~$0.00 | ~$0.00 |
| **AWS Lambda + SNS + SQS DLQ** | Procesador de fraude (Free Tier) | $0.00 | $0.00 |
| **CloudWatch + CloudTrail + Budgets** | Logs 14d + 1 Dashboard + <10 Alarmas + 1 Trail | ~$0.00 | ~$0.00 |
| **Gateway VPC Endpoints** | DynamoDB + S3 | $0.00 | $0.00 |
| **AWS WAF v2** | 1 Web ACL + 3 reglas (Managed + Rate Limit) | ~$8.00 | ~$0.53 |
| **Application Load Balancer** | 1 ALB Multi-AZ (bajo tráfico) | ~$16.50 | ~$1.10 |
| **ECS Fargate (2 tasks Multi-AZ)** | 2 × (0.25 vCPU / 0.5 GB RAM) | ~$17.80 | ~$1.19 |
| **Interface VPC Endpoints (2 AZs)** | `ecr.api`, `ecr.dkr`, `logs` (3 × 2 = 6 ENIs) | ~$43.80 | ~$2.92 |
| **Total Estimado** | | **~$86.10 / mes** | **~$5.74 USD** |

> **Control de costos implementado:** retención de logs a 14 días, AWS Managed Keys ($0 vs KMS CMK), `X-Correlation-Id` ($0 vs X-Ray Endpoint +$14.60/mes), Lambda fuera de VPC ($0 vs SQS Endpoint +$14.60/mes), AWS Budget activo y workflow manual `destroy.yml` para apagar toda la infra al finalizar pruebas.

---

## Verificación Local del Backend

```bash
cd backend
uv sync
uv run pytest -v
uv run ruff check app tests ../lambda
uv run bandit -r app ../lambda -q
```

---

## Verificación de Observabilidad y Alarma 5xx (Solo `dev`)

Para validar de extremo a extremo los logs estructurados (`status_code: 500`), el Dashboard del ALB y la alarma `nequi-dev-alb-5xx` → SNS, el backend expone el endpoint protegido `POST /api/debug/error` (**requiere JWT válido de Cognito** y solo está habilitado cuando `ENVIRONMENT=dev`; en otros entornos retorna `404`).

1. Inicia sesión en el Frontend SPA de Ñequi.
2. Abre la consola del navegador (`F12` → **Console**) y ejecuta:

```js
fetch('/api/debug/error', {
  method: 'POST',
  headers: { Authorization: `Bearer ${JSON.parse(sessionStorage.getItem('nequi_session_v1')).token}` }
}).then(r => console.log('Status:', r.status, 'Correlation-Id:', r.headers.get('X-Correlation-Id')))
```

3. Verifica en **AWS Console (`us-east-2`)**:
   * **CloudWatch Logs (`/ecs/nequi-dev-backend`):** filtra por el `X-Correlation-Id` impreso para ver `simulated_server_error` y `http_request` con `"status_code": 500`.
   * **CloudWatch Dashboard (`nequi-dev-operations`):** incremento en `HTTPCode_Target_5XX_Count`.
   * **CloudWatch Alarms (`nequi-dev-alb-5xx`):** pasa a `In alarm` en ~1 minuto y dispara el topic SNS.

*(Opcional — validar integridad criptográfica SHA-256 + RSA de CloudTrail desde AWS CLI):*

```bash
aws cloudtrail validate-logs \
  --trail-arn arn:aws:cloudtrail:us-east-2:<ACCOUNT_ID>:trail/nequi-dev-trail \
  --start-time 2026-11-29T00:00:00Z \
  --region us-east-2
```

---

## Despliegue Automatizado desde Cero (OIDC + GitHub Actions)

### 1. Configurar OIDC una única vez en tu proyecto AWS (cero Access Keys estáticas)
```bash
cd infra/bootstrap-oidc
terraform init
terraform apply -var="github_repo=<tu-usuario>/<tu-repo>"
```
Copia el output `github_actions_role_arn` y guárdalo en GitHub → **Settings → Secrets and variables → Actions → New repository secret**:
* Nombre: `AWS_DEPLOY_ROLE_ARN`

### 2. Ejecutar el despliegue completo
* Haz `push` a `main` o lanza manualmente el workflow **`Nequi CI/CD Pipeline`** en la pestaña **Actions**.
* El pipeline ejecuta en orden: **Gate 1** (`ruff`, `pytest`, `terraform fmt/validate`) → **Gate 2** (`Bandit`, `Trivy FS/Secrets/IaC`) → **Gate 3** (`S3 tfstate` auto-bootstrap, ECR, `docker build`, `Trivy Image Scan`, `docker push`, `terraform apply`, sync del Frontend con `config.js` a S3, invalidación de CloudFront y smoke test contra `/api/health`).

### 3. Apagar infraestructura (Control de Costos)
* Ejecuta manualmente el workflow **`Nequi Destroy Infrastructure (Cost Control)`** ingresando `DESTROY` como confirmación.
