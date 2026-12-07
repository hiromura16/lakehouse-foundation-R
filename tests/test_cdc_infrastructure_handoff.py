"""同じ実行のOCI受け渡し契約を合成データだけで検査する。"""

import json
import subprocess
import tarfile
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tests.integration.sqlserver import cdc_infrastructure_handoff as handoff
from tests.test_cdc_infrastructure_images import fixture, pack


class HandoffTest(unittest.TestCase):
    """GitHub・Docker非接続で証跡とロード境界を確認する。"""

    def setUp(self):
        """二つの異なるlinux/amd64 OCI tarと上流の合成証跡を用意する。"""
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.archives = self.root / "fixtures"
        self.archives.mkdir()
        self.identity = {
            "repository": "fixture",
            "run_id": "123",
            "attempt": "2",
            "sha": "a" * 40,
        }
        self.rows = {}
        for slot in handoff.SLOTS:
            lock, files, _, raw_config = fixture(extra_layer=slot == "connect")
            row = {
                "archive_sha256": "sha256:"
                + pack(self.archives / f"{slot}.tar", files),
                "manifest": lock["manifest"],
                "config": lock["config"],
            }
            self.rows[slot] = row
            (self.archives / f"{slot}.json").write_text(json.dumps(row))
            if slot == "connect":
                source = {
                    **lock,
                    "layers": json.loads(raw_config)["rootfs"]["diff_ids"][:1],
                }
                (self.archives / "connect-source.json").write_text(
                    json.dumps(source)
                )
        self.expected = handoff.seal(self.archives, self.identity)

    def test_sealed_receipts_and_exact_engine_ids(self):
        """両アーカイブを同じSHAで確認し、各AliasとIDを照合する。"""
        engine = Mock(side_effect=self.engine)
        with patch.object(handoff, "command", engine):
            handoff.consumer(self.archives, self.identity, self.expected)
        calls = [call.args[0] for call in engine.call_args_list]
        self.assertEqual(sum("load" in call for call in calls), 2)
        self.assertEqual(sum("tag" in call for call in calls), 2)
        self.assertEqual(sum("inspect" in call for call in calls), 6)

    def engine(self, args):
        """合成IDに一致するlinux/amd64インスペクション応答だけを返す。"""
        if "inspect" in args:
            ref = args[-1]
            for slot, row in self.rows.items():
                if ref == row["manifest"] or f"-{slot}:" in ref:
                    manifest = row["manifest"]
                    return (
                        "\n".join(
                            json.dumps(value)
                            for value in (
                                {
                                    "mediaType": handoff.images.OCI_MANIFEST,
                                    "digest": manifest,
                                },
                                manifest,
                                "linux",
                                "amd64",
                            )
                        )
                        + "\n"
                    ).encode()
            self.fail("unexpected image reference")
        return b""

    def test_previous_attempt_or_checkout_refuses_before_loading(self):
        """試行、実行、checkoutの相違はローカルロードに到達しない。"""
        for key, value in (
            ("attempt", "1"),
            ("run_id", "1234"),
            ("sha", "b" * 40),
        ):
            with (
                self.subTest(key=key),
                patch.object(handoff, "command") as engine,
            ):
                with self.assertRaisesRegex(
                    handoff.HandoffError, "HANDOFF_IDENTITY"
                ):
                    handoff.consumer(
                        self.archives,
                        {**self.identity, key: value},
                        self.expected,
                    )
                engine.assert_not_called()

    def test_wrong_outer_digest_and_tampered_archive(self):
        """復号後の証跡差分とOCI tar差分をロード前に拒否する。"""
        with patch.object(handoff, "command") as engine:
            with self.assertRaisesRegex(
                handoff.HandoffError, "HANDOFF_DIGEST"
            ):
                handoff.consumer(
                    self.archives, self.identity, "sha256:" + "0" * 64
                )
            with (self.archives / "connect.tar").open("ab") as stream:
                stream.write(b"modified")
            with self.assertRaisesRegex(
                handoff.images.ImageError, "ARCHIVE_SHA256_MISMATCH"
            ):
                handoff.consumer(self.archives, self.identity, self.expected)
            engine.assert_not_called()

    def test_missing_or_wrong_engine_id_is_fatal(self):
        """イメージ読込失敗やIDの不一致は再ビルドせず停止する。"""
        for error in (True, False):

            def engine(args):
                if "load" in args and error:
                    raise subprocess.CalledProcessError(1, args)
                return b""

            with (
                self.subTest(error=error),
                patch.object(handoff, "command", side_effect=engine),
            ):
                with self.assertRaises(
                    (subprocess.CalledProcessError, handoff.images.ImageError)
                ):
                    handoff.consumer(
                        self.archives, self.identity, self.expected
                    )

    def test_packed_whitelist_and_byte_preservation(self):
        """許可された通常ファイルだけを、同一バイトで書き出す。"""
        archive = self.root / "transport.tar"
        dest = self.root / "destination"
        dest.mkdir()
        files = {
            path.name: path.read_bytes() for path in self.archives.iterdir()
        }
        pack(archive, files)
        handoff.extract(dest, archive)
        self.assertEqual(
            {path.name: path.read_bytes() for path in dest.iterdir()}, files
        )
        for index, entry in enumerate(
            ("../outside", "kafka.tar", "unexpected.log")
        ):
            with self.subTest(entry=entry):
                other = self.root / f"destination-{index}"
                other.mkdir()
                pack(archive, files, [(entry, b"unexpected")])
                with self.assertRaisesRegex(
                    handoff.HandoffError, "UNEXPECTED_PACKED_MEMBER"
                ):
                    handoff.extract(other, archive)
        self.assertFalse((self.root / "outside").exists())
        link_target = self.root / "bad-link"
        link_target.mkdir()
        with tarfile.open(archive, "w") as writer:
            entry = tarfile.TarInfo("kafka.tar")
            entry.type = tarfile.SYMTYPE
            entry.linkname = "unexpected"
            writer.addfile(entry)
        with self.assertRaisesRegex(
            handoff.HandoffError, "UNEXPECTED_PACKED_MEMBER"
        ):
            handoff.extract(link_target, archive)

    def test_cleanup_removes_only_owned_scoped_directories(self):
        """成功・失敗後も他の場所や所有者境界に触れずに破棄する。"""
        with patch.object(
            handoff, "hosted_identity", return_value=self.identity
        ):
            oci = self.root / "cdc-infrastructure-oci.abcdefgh"
            ciphertext = self.root / "cdc-infrastructure-cipher.abcdefgh"
            for directory in (oci, ciphertext):
                directory.mkdir(mode=0o700)
                (directory / "synthetic").write_bytes(b"artifact")
            outsider = self.root / "unrelated"
            outsider.mkdir(mode=0o700)
            handoff.cleanup(
                {
                    "CDC_INFRA_ARCHIVES_DIR": str(oci),
                    "CDC_INFRA_CIPHERTEXT_DIR": str(ciphertext),
                },
                self.root,
            )
            self.assertFalse(oci.exists())
            self.assertFalse(ciphertext.exists())
            self.assertTrue(outsider.exists())
            link = self.root / "cdc-infrastructure-oci.badbadbad"
            link.symlink_to(outsider, target_is_directory=True)
            with self.assertRaisesRegex(
                handoff.HandoffError, "RUNNER_DIRECTORY"
            ):
                handoff.cleanup(
                    {"CDC_INFRA_ARCHIVES_DIR": str(link)}, self.root
                )
            self.assertTrue(outsider.exists())
