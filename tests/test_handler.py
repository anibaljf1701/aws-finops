import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lambda"))
import handler


class HandlerTests(unittest.TestCase):
    def test_opt_out_matches_configured_tag_and_value_case_insensitively(self):
        with patch.dict(os.environ, {"OPT_OUT_TAG_KEY": "Janitor", "OPT_OUT_TAG_VALUE": "skip"}):
            self.assertTrue(handler._opted_out([{"Key": "Janitor", "Value": "SKIP"}]))
            self.assertFalse(handler._opted_out([{"Key": "Janitor", "Value": "keep"}]))

    def test_dry_run_does_not_call_destructive_ec2_api(self):
        candidate = {"id": "vol-123", "action": "DELETE_VOLUME"}

        with patch.object(handler.ec2, "delete_volume") as delete_volume:
            status = handler._apply(candidate, dry_run=True)

        self.assertEqual(status, "SIMULATED")
        delete_volume.assert_not_called()

    def test_live_volume_cleanup_calls_delete_volume(self):
        candidate = {"id": "vol-123", "action": "DELETE_VOLUME"}

        with patch.object(handler.ec2, "delete_volume") as delete_volume:
            status = handler._apply(candidate, dry_run=False)

        self.assertEqual(status, "DELETED")
        delete_volume.assert_called_once_with(VolumeId="vol-123")

    def test_discovery_uses_creation_age_and_excludes_ami_snapshots(self):
        now = datetime.now(timezone.utc)
        pages = {
            "describe_volumes": [{"Volumes": [
                {"VolumeId": "vol-old", "CreateTime": now - timedelta(days=31), "Size": 10, "Tags": []},
                {"VolumeId": "vol-new", "CreateTime": now - timedelta(days=29), "Size": 10, "Tags": []},
            ]}],
            "describe_images": [{"Images": [{"BlockDeviceMappings": [
                {"Ebs": {"SnapshotId": "snap-in-ami"}},
            ]}]}],
            "describe_snapshots": [{"Snapshots": [
                {
                    "SnapshotId": "snap-old",
                    "StartTime": now - timedelta(days=31),
                    "VolumeSize": 100,
                    "FullSnapshotSizeInBytes": 2 * (1024 ** 3),
                    "Tags": [],
                },
                {
                    "SnapshotId": "snap-in-ami",
                    "StartTime": now - timedelta(days=60),
                    "VolumeSize": 20,
                    "FullSnapshotSizeInBytes": 20 * (1024 ** 3),
                    "Tags": [],
                },
            ]}],
            "describe_addresses": [{"Addresses": [
                {"AllocationId": "eipalloc-free", "PublicIp": "192.0.2.10", "Tags": []},
                {"AllocationId": "eipalloc-associated", "AssociationId": "eipassoc-123", "Tags": []},
            ]}],
        }

        def paginator(operation):
            mocked = Mock()
            mocked.paginate.return_value = pages[operation]
            return mocked

        with patch.dict(os.environ, {
            "UNATTACHED_VOLUME_MIN_AGE_DAYS": "30",
            "SNAPSHOT_RETENTION_DAYS": "30",
            "MONTHLY_EBS_VOLUME_USD_PER_GB": "0.08",
            "MONTHLY_ELASTIC_IP_USD": "3.60",
        }), patch.object(handler.ec2, "get_paginator", side_effect=paginator):
            candidates = handler._discover_candidates()

        candidate_ids = {candidate["id"] for candidate in candidates}
        self.assertEqual(candidate_ids, {"vol-old", "snap-old", "eipalloc-free"})
        snapshot_candidate = next(candidate for candidate in candidates if candidate["id"] == "snap-old")
        self.assertIsNone(snapshot_candidate["savings"])
        self.assertEqual(
            snapshot_candidate["details"]["full_snapshot_size_bytes"], 2 * (1024 ** 3)
        )

    def test_lambda_dry_run_audits_simulation_without_deleting(self):
        candidate = {
            "id": "vol-123",
            "type": "EBS_VOLUME",
            "action": "DELETE_VOLUME",
            "tags": [],
            "savings": 0.8,
            "details": {"size_gb": 10},
        }
        snapshot_candidate = {
            "id": "snap-123",
            "type": "EBS_SNAPSHOT",
            "action": "DELETE_SNAPSHOT",
            "tags": [],
            "savings": None,
            "details": {"full_snapshot_size_bytes": 2 * (1024 ** 3)},
        }
        table = Mock()
        table.get_item.return_value = {"Item": {"realized_monthly_savings_usd": 0}}
        dynamodb = Mock()
        dynamodb.Table.return_value = table

        with patch.dict(os.environ, {"AUDIT_TABLE_NAME": "audit", "DRY_RUN": "true"}), \
                patch.object(handler, "dynamodb", dynamodb), \
                patch.object(handler, "_discover_candidates", return_value=[candidate, snapshot_candidate]), \
                patch.object(handler, "_send_report") as send_report, \
                patch.object(handler.ec2, "delete_volume") as delete_volume:
            result = handler.lambda_handler({}, None)

        self.assertEqual(result["statusCode"], 200)
        self.assertEqual(table.put_item.call_count, 2)
        audit_items = [call.kwargs["Item"] for call in table.put_item.call_args_list]
        audited_item = next(item for item in audit_items if item["resource_key"] == "vol-123")
        snapshot_audit = next(item for item in audit_items if item["resource_key"] == "snap-123")
        self.assertEqual(audited_item["status"], "SIMULATED")
        self.assertIn("expires_at", audited_item)
        self.assertIsNone(snapshot_audit["estimated_monthly_savings_usd"])
        self.assertEqual(snapshot_audit["savings_estimate_status"], "NOT_QUANTIFIED")
        delete_volume.assert_not_called()
        send_report.assert_called_once()
        report = send_report.call_args.args[0]
        self.assertEqual(report["simulated"], 2)
        self.assertEqual(report["unquantified_savings_resources"], 1)
        self.assertAlmostEqual(report["potential_monthly_savings"], 0.8)
        self.assertEqual(report["deleted"], 0)
        self.assertEqual(report["realized_monthly_savings"], 0.0)

    def test_lambda_deletes_unquantified_snapshot_without_adding_savings(self):
        candidate = {
            "id": "snap-123",
            "type": "EBS_SNAPSHOT",
            "action": "DELETE_SNAPSHOT",
            "tags": [],
            "savings": None,
            "details": {"full_snapshot_size_bytes": 2 * (1024 ** 3)},
        }
        table = Mock()
        table.get_item.return_value = {}
        dynamodb = Mock()
        dynamodb.Table.return_value = table

        with patch.dict(os.environ, {"AUDIT_TABLE_NAME": "audit", "DRY_RUN": "false"}), \
                patch.object(handler, "dynamodb", dynamodb), \
                patch.object(handler, "_discover_candidates", return_value=[candidate]), \
                patch.object(handler, "_send_report") as send_report, \
                patch.object(handler.ec2, "delete_snapshot") as delete_snapshot, \
                patch.object(handler, "_record_realized_savings") as record_savings:
            result = handler.lambda_handler({}, None)

        self.assertEqual(result["statusCode"], 200)
        delete_snapshot.assert_called_once_with(SnapshotId="snap-123")
        record_savings.assert_not_called()
        report = send_report.call_args.args[0]
        self.assertEqual(report["deleted"], 1)
        self.assertEqual(report["unquantified_savings_resources"], 1)
        self.assertEqual(report["realized_monthly_savings"], 0.0)

    def test_smtp_starttls_is_started_before_authentication(self):
        server = Mock()
        server.__enter__ = Mock(return_value=server)
        server.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "587",
            "SMTP_USE_STARTTLS": "true",
            "SMTP_SECRET_ARN": "secret-arn",
            "SMTP_FROM": "finops@example.com",
            "SMTP_RECIPIENTS": "ops@example.com",
        }), patch.object(handler.secrets, "get_secret_value", return_value={
            "SecretString": '{"username":"user","password":"password"}'
        }), patch.object(handler.smtplib, "SMTP", return_value=server), \
                patch.object(handler.ssl, "create_default_context") as tls_context:
            handler._send_report({"run_date": "now", "dry_run": True, "detected": 0,
                                  "simulated": 0, "deleted": 0, "failed": 0,
                                  "potential_monthly_savings": 0,
                                  "unquantified_savings_resources": 0,
                                  "realized_monthly_savings": 0,
                                  "lifetime_realized_monthly_savings": 0, "lines": []})

        self.assertLess(
            server.method_calls.index(call.starttls(context=tls_context.return_value)),
            server.method_calls.index(call.login("user", "password")),
        )
        server.starttls.assert_called_once_with(context=tls_context.return_value)
        server.login.assert_called_once_with("user", "password")

    def test_smtp_implicit_tls_uses_ssl_before_authentication(self):
        server = Mock()
        server.__enter__ = Mock(return_value=server)
        server.__exit__ = Mock(return_value=False)
        with patch.dict(os.environ, {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "465",
            "SMTP_USE_STARTTLS": "false",
            "SMTP_SECRET_ARN": "secret-arn",
            "SMTP_FROM": "finops@example.com",
            "SMTP_RECIPIENTS": "ops@example.com",
        }), patch.object(handler.secrets, "get_secret_value", return_value={
            "SecretString": '{"username":"user","password":"password"}'
        }), patch.object(handler.smtplib, "SMTP_SSL", return_value=server) as smtp_ssl, \
                patch.object(handler.ssl, "create_default_context") as tls_context:
            handler._send_report({"run_date": "now", "dry_run": True, "detected": 0,
                                  "simulated": 0, "deleted": 0, "failed": 0,
                                  "potential_monthly_savings": 0,
                                  "unquantified_savings_resources": 0,
                                  "realized_monthly_savings": 0,
                                  "lifetime_realized_monthly_savings": 0, "lines": []})

        server.login.assert_called_once_with("user", "password")
        smtp_ssl.assert_called_once_with(
            "smtp.example.com", 465, context=tls_context.return_value
        )

    def test_smtp_rejects_plaintext_configuration_before_connecting(self):
        with patch.dict(os.environ, {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "587",
            "SMTP_USE_STARTTLS": "false",
        }), patch.object(handler.smtplib, "SMTP") as smtp, \
                patch.object(handler.secrets, "get_secret_value") as get_secret:
            with self.assertRaisesRegex(ValueError, "must be true"):
                handler._send_report({})

        smtp.assert_not_called()
        get_secret.assert_not_called()

    def test_smtp_rejects_starttls_on_implicit_tls_port(self):
        with patch.dict(os.environ, {
            "SMTP_HOST": "smtp.example.com",
            "SMTP_PORT": "465",
            "SMTP_USE_STARTTLS": "true",
        }), patch.object(handler.smtplib, "SMTP_SSL") as smtp_ssl:
            with self.assertRaisesRegex(ValueError, "requires implicit TLS"):
                handler._send_report({})

        smtp_ssl.assert_not_called()


if __name__ == "__main__":
    unittest.main()