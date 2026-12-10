# FinOps Cloud Janitor

Plantilla reutilizable de Terraform para inventariar y limpiar recursos AWS ociosos, con controles de opt-out, dry-run, bitacora DynamoDB y reporte ejecutivo por SMTP.

## Recursos auditados

- Volumenes EBS en estado `available` cuya antiguedad supera `unattached_volume_min_age_days`.
- Snapshots propios con mas antiguedad que `snapshot_retention_days`, excluyendo los referenciados por AMI registradas.
- Elastic IP sin asociacion.

Para esta version, la antiguedad de un volumen EBS se mide desde su fecha de creacion (`CreateTime`). Solo se considera candidato cuando esta en estado `available` y supera `unattached_volume_min_age_days`. Esta regla no representa el tiempo transcurrido desde su desacoplamiento: un volumen creado hace tiempo y desacoplado recientemente puede ser candidato. La API de EC2 no expone directamente la fecha de desacoplamiento; si mas adelante se requiere ese dato, habra que incorporar eventos de CloudTrail y mantener estado historico.

## Controles de seguridad

- `dry_run = true` por defecto. En ese modo se registran y notifican acciones simuladas, sin ejecutar borrados ni liberar direcciones.
- Una etiqueta con `opt_out_tag_key` y valor igual a `opt_out_tag_value` excluye el recurso. Valor predeterminado: `CloudJanitor=true`.
- La politica IAM limita acciones de escritura a los verbos de limpieza, DynamoDB, logs y lectura de un unico secreto SMTP. Las acciones `Describe` de EC2 requieren `Resource = "*"` en IAM.
- El rol de Scheduler solo puede invocar esta funcion Lambda.
- Los eventos por recurso tienen TTL de 90 dias. El item `SUMMARY/LIFETIME` conserva el ahorro mensual estimado realizado acumulado y no expira.
- Los snapshots referenciados por AMI propias se excluyen. La limpieza de snapshots y volumenes aun puede ser irreversible; validar primero en dry-run y usar opt-out donde corresponda.
- SMTP requiere transporte cifrado: el puerto 465 usa TLS implicito con `smtp_use_starttls = false`; cualquier otro puerto debe usar STARTTLS con `smtp_use_starttls = true`. El handler rechaza configuraciones incompatibles antes de conectarse y nunca reintenta autenticacion en texto claro.

## Estructura

```text
.
|-- iam.tf
|-- main.tf
|-- outputs.tf
|-- variables.tf
|-- versions.tf
|-- terraform.tfvars.example
`-- lambda/
    `-- handler.py
```

## Configuracion

1. Crear previamente un secreto de Secrets Manager con este formato JSON:

   ```json
   {"username":"smtp-user","password":"smtp-password"}
   ```

2. Copiar `terraform.tfvars.example` a `terraform.tfvars` y completar region, zona horaria, SMTP, destinatarios y ARN del secreto. Para SMTP implicito TLS en puerto 465, configurar `smtp_use_starttls = false`; en otros puertos compatibles con STARTTLS, dejarlo en `true`. Ajustar los precios mensuales por GB segun region y tipo de almacenamiento; son estimaciones, no una consulta a AWS Pricing.
3. Mantener `dry_run = true` durante la validacion inicial. Confirmar los recursos y estimaciones en el correo antes de habilitar eliminaciones con `dry_run = false`.
4. Verificar que la identidad que despliega Terraform pueda crear IAM, Lambda, DynamoDB, CloudWatch Logs y EventBridge Scheduler. La lectura del secreto SMTP la realiza el rol de ejecucion Lambda.

## Despliegue

Desde la raiz del proyecto:

```sh
python -m unittest discover -s tests -v
terraform init
terraform fmt -check -recursive
terraform validate
terraform plan -var-file=terraform.tfvars
terraform apply -var-file=terraform.tfvars
```

El Scheduler se ejecuta diariamente a las 23:00 segun `schedule_timezone` (UTC por defecto). `schedule_enabled` permite desplegarlo deshabilitado durante la preparacion.

## Ahorro reportado

El reporte cuantifica ahorro mensual solo para recursos con una tarifa aplicable: volumenes EBS por capacidad aprovisionada y Elastic IP sin asociar. Para snapshots incrementales, no asigna ahorro monetario porque `DescribeSnapshots` no identifica los bytes facturables que realmente dejarian de almacenarse al borrar un snapshot; `FullSnapshotSizeInBytes` se conserva en la bitacora como dato informativo, no como base de ahorro. El correo y la auditoria cuentan estos recursos como `NOT_QUANTIFIED`, evitando presentar el tamaño completo como ahorro. Los montos cuantificados siguen siendo estimaciones basadas en tarifas configurables, no ahorro financiero observado; no prorratean el mes ni sustituyen el calculo de Cost Explorer.