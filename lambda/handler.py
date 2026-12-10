import json
import os
import smtplib
import ssl
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import EmailMessage

import boto3
from botocore.exceptions import ClientError


ec2 = boto3.client("ec2")
dynamodb = boto3.resource("dynamodb")
secrets = boto3.client("secretsmanager")


def _env_bool(name, default=False):
    return os.getenv(name, str(default)).lower() == "true"


def _env_float(name, default):
    return float(os.getenv(name, str(default)))


def _opted_out(tags):
    expected = os.getenv("OPT_OUT_TAG_VALUE", "true")
    key = os.getenv("OPT_OUT_TAG_KEY", "CloudJanitor")
    return any(tag.get("Key") == key and tag.get("Value", "").lower() == expected.lower() for tag in tags)


def _audit(table, resource_key, resource_type, action, status, savings, details):
    now = datetime.now(timezone.utc)
    ttl_days = int(os.getenv("AUDIT_TTL_DAYS", "90"))
    table.put_item(Item={
        "resource_key": resource_key,
        "event_id": f"{now.isoformat()}#{uuid.uuid4().hex}",
        "resource_type": resource_type,
        "action": action,
        "status": status,
        "estimated_monthly_savings_usd": (
            Decimal(str(round(savings, 4))) if savings is not None else None
        ),
        "savings_estimate_status": "ESTIMATED" if savings is not None else "NOT_QUANTIFIED",
        "details": json.dumps(details, default=str),
        "created_at": now.isoformat(),
        "expires_at": int(time.time()) + ttl_days * 86400,
    })


def _record_realized_savings(table, savings):
    if savings <= 0:
        return Decimal("0")
    result = table.update_item(
        Key={"resource_key": "SUMMARY", "event_id": "LIFETIME"},
        UpdateExpression="ADD realized_monthly_savings_usd :amount",
        ExpressionAttributeValues={":amount": Decimal(str(round(savings, 4)))},
        ReturnValues="UPDATED_NEW",
    )
    return result["Attributes"]["realized_monthly_savings_usd"]


def _snapshot_ids_in_amis():
    snapshot_ids = set()
    paginator = ec2.get_paginator("describe_images")
    for page in paginator.paginate(Owners=["self"]):
        for image in page.get("Images", []):
            for mapping in image.get("BlockDeviceMappings", []):
                snapshot_id = mapping.get("Ebs", {}).get("SnapshotId")
                if snapshot_id:
                    snapshot_ids.add(snapshot_id)
    return snapshot_ids


def _discover_candidates():
    now = datetime.now(timezone.utc)
    volume_age = timedelta(days=_env_float("UNATTACHED_VOLUME_MIN_AGE_DAYS", 30))
    snapshot_age = timedelta(days=_env_float("SNAPSHOT_RETENTION_DAYS", 30))
    volume_rate = _env_float("MONTHLY_EBS_VOLUME_USD_PER_GB", 0.08)
    eip_monthly = _env_float("MONTHLY_ELASTIC_IP_USD", 3.60)
    candidates = []

    for page in ec2.get_paginator("describe_volumes").paginate(
        Filters=[{"Name": "status", "Values": ["available"]}]
    ):
        for volume in page.get("Volumes", []):
            if now - volume["CreateTime"] < volume_age:
                continue
            candidates.append({
                "id": volume["VolumeId"],
                "type": "EBS_VOLUME",
                "action": "DELETE_VOLUME",
                "tags": volume.get("Tags", []),
                "savings": volume.get("Size", 0) * volume_rate,
                "details": {"size_gb": volume.get("Size"), "create_time": volume["CreateTime"]},
            })

    ami_snapshot_ids = _snapshot_ids_in_amis()
    for page in ec2.get_paginator("describe_snapshots").paginate(OwnerIds=["self"]):
        for snapshot in page.get("Snapshots", []):
            if now - snapshot["StartTime"] < snapshot_age or snapshot["SnapshotId"] in ami_snapshot_ids:
                continue
            candidates.append({
                "id": snapshot["SnapshotId"],
                "type": "EBS_SNAPSHOT",
                "action": "DELETE_SNAPSHOT",
                "tags": snapshot.get("Tags", []),
                "savings": None,
                "details": {
                    "full_snapshot_size_bytes": snapshot.get("FullSnapshotSizeInBytes"),
                    "start_time": snapshot["StartTime"],
                },
            })

    for page in ec2.get_paginator("describe_addresses").paginate():
        for address in page.get("Addresses", []):
            if address.get("AssociationId"):
                continue
            allocation_id = address.get("AllocationId")
            resource_id = allocation_id or address.get("PublicIp")
            candidates.append({
                "id": resource_id,
                "type": "ELASTIC_IP",
                "action": "RELEASE_ADDRESS",
                "tags": address.get("Tags", []),
                "savings": eip_monthly,
                "details": {"public_ip": address.get("PublicIp"), "allocation_id": allocation_id},
            })
    return candidates


def _apply(candidate, dry_run):
    if dry_run:
        return "SIMULATED"
    if candidate["action"] == "DELETE_VOLUME":
        ec2.delete_volume(VolumeId=candidate["id"])
    elif candidate["action"] == "DELETE_SNAPSHOT":
        ec2.delete_snapshot(SnapshotId=candidate["id"])
    else:
        params = {"AllocationId": candidate["id"]} if candidate["id"].startswith("eipalloc-") else {"PublicIp": candidate["id"]}
        ec2.release_address(**params)
    return "DELETED"


def _send_report(report):
    host = os.environ["SMTP_HOST"]
    port = int(os.getenv("SMTP_PORT", "587"))
    use_starttls = _env_bool("SMTP_USE_STARTTLS", True)
    if port == 465 and use_starttls:
        raise ValueError("SMTP port 465 requires implicit TLS with SMTP_USE_STARTTLS=false")
    if port != 465 and not use_starttls:
        raise ValueError("SMTP_USE_STARTTLS must be true unless using implicit TLS on port 465")

    secret_value = secrets.get_secret_value(SecretId=os.environ["SMTP_SECRET_ARN"])
    credentials = json.loads(secret_value["SecretString"])
    message = EmailMessage()
    message["Subject"] = f"FinOps Cloud Janitor: {report['run_date']}"
    message["From"] = os.environ["SMTP_FROM"]
    recipients = [value.strip() for value in os.environ["SMTP_RECIPIENTS"].split(",") if value.strip()]
    message["To"] = ", ".join(recipients)
    message.set_content(
        "FinOps Cloud Janitor - reporte ejecutivo\n\n"
        f"Fecha UTC: {report['run_date']}\n"
        f"Modo: {'DRY-RUN' if report['dry_run'] else 'EJECUCION'}\n"
        f"Recursos detectados: {report['detected']}\n"
        f"Acciones simuladas: {report['simulated']}\n"
        f"Acciones ejecutadas: {report['deleted']}\n"
        f"Acciones fallidas: {report['failed']}\n"
        f"Ahorro mensual potencial cuantificado: USD {report['potential_monthly_savings']:.2f}\n"
        f"Recursos sin ahorro cuantificado: {report['unquantified_savings_resources']}\n"
        f"Ahorro mensual estimado de acciones ejecutadas: USD {report['realized_monthly_savings']:.2f}\n"
        f"Ahorro mensual estimado acumulado: USD {report['lifetime_realized_monthly_savings']:.2f}\n\n"
        "Detalle por recurso:\n"
        + ("\n".join(report["lines"]) if report["lines"] else "No se detectaron recursos elegibles.")
    )

    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ssl.create_default_context()) as server:
            server.login(credentials["username"], credentials["password"])
            server.send_message(message)
        return

    with smtplib.SMTP(host, port) as server:
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.ehlo()
        server.login(credentials["username"], credentials["password"])
        server.send_message(message)


def lambda_handler(event, context):
    table = dynamodb.Table(os.environ["AUDIT_TABLE_NAME"])
    dry_run = _env_bool("DRY_RUN", True)
    report = {
        "run_date": datetime.now(timezone.utc).isoformat(),
        "dry_run": dry_run,
        "detected": 0,
        "simulated": 0,
        "deleted": 0,
        "failed": 0,
        "potential_monthly_savings": 0.0,
        "unquantified_savings_resources": 0,
        "realized_monthly_savings": 0.0,
        "lifetime_realized_monthly_savings": 0.0,
        "lines": [],
    }

    for candidate in _discover_candidates():
        report["detected"] += 1
        if candidate["savings"] is None:
            report["unquantified_savings_resources"] += 1
        else:
            report["potential_monthly_savings"] += candidate["savings"]
        status = "OPTED_OUT" if _opted_out(candidate["tags"]) else None
        try:
            if status is None:
                status = _apply(candidate, dry_run)
                if status == "SIMULATED":
                    report["simulated"] += 1
                elif status == "DELETED":
                    report["deleted"] += 1
                    if candidate["savings"] is not None:
                        report["realized_monthly_savings"] += candidate["savings"]
            else:
                report["lines"].append(f"{candidate['type']} {candidate['id']}: excluido por opt-out")
            _audit(table, candidate["id"], candidate["type"], candidate["action"], status, candidate["savings"], candidate["details"])
            if status != "OPTED_OUT":
                if candidate["savings"] is None:
                    report["lines"].append(
                        f"{candidate['type']} {candidate['id']}: {status}, ahorro mensual no cuantificado"
                    )
                else:
                    report["lines"].append(
                        f"{candidate['type']} {candidate['id']}: {status}, USD {candidate['savings']:.2f}/mes"
                    )
        except ClientError as error:
            report["failed"] += 1
            _audit(table, candidate["id"], candidate["type"], candidate["action"], "FAILED", candidate["savings"], {**candidate["details"], "error": str(error)})
            report["lines"].append(f"{candidate['type']} {candidate['id']}: FAILED ({error.response['Error']['Code']})")

    if report["realized_monthly_savings"]:
        lifetime = _record_realized_savings(table, report["realized_monthly_savings"])
        report["lifetime_realized_monthly_savings"] = float(lifetime)
    else:
        summary = table.get_item(Key={"resource_key": "SUMMARY", "event_id": "LIFETIME"})
        report["lifetime_realized_monthly_savings"] = float(
            summary.get("Item", {}).get("realized_monthly_savings_usd", Decimal("0"))
        )

    _send_report(report)
    return {"statusCode": 200, "body": json.dumps(report, default=str)}