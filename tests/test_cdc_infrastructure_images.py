"""オフラインの合成OCIで実行せずに整合性エラーを再現する。"""

import gzip
import json
import sys
import tarfile
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cdc_infrastructure_images as images  # noqa: E402


def fixture(
    arch="amd64",
    *,
    compressed=False,
    bad_diff=False,
    java_version=None,
):
    """本物のOCIと同じdescriptor関係を持つ最小の合成アーカイブ。"""
    layer_type = "application/vnd.oci.image.layer.v1.tar"
    config_type = "application/vnd.oci.image.config.v1+json"
    payload = b"synthetic layer bytes"
    layer = gzip.compress(payload, mtime=0) if compressed else payload
    if compressed:
        layer_type += "+gzip"
    diff = images.digest(b"wrong" if bad_diff else payload)

    def blob(data, mime):
        return {
            "digest": images.digest(data),
            "size": len(data),
            "mediaType": mime,
        }

    def encode(data):
        return json.dumps(data).encode()

    config_fields = {
        "os": "linux",
        "architecture": arch,
        "rootfs": {"type": "layers", "diff_ids": [diff]},
    }
    if java_version is not None:
        config_fields["config"] = {"Env": [f"JAVA_VERSION={java_version}"]}
    config = encode(config_fields)
    config_desc = blob(config, config_type)
    manifest = encode(
        {
            "schemaVersion": 2,
            "mediaType": images.OCI_MANIFEST,
            "config": config_desc,
            "layers": [blob(layer, layer_type)],
        }
    )
    image = blob(manifest, images.OCI_MANIFEST)
    image["platform"] = {"os": "linux", "architecture": "amd64"}
    index = encode(
        {
            "schemaVersion": 2,
            "mediaType": images.OCI_INDEX,
            "manifests": [image],
        }
    )
    blobs = {
        ("blobs/sha256/" + images.digest(data).split(":")[1]): data
        for data in (config, layer, manifest)
    }
    lock = {
        "index": images.digest(index),
        "manifest": image["digest"],
        "config": config_desc["digest"],
    }
    return (
        lock,
        {
            "index.json": index,
            "oci-layout": encode({"imageLayoutVersion": "1.0.0"}),
            **blobs,
        },
        manifest,
        config,
    )


def pack(path, files, additional=()):
    """安全に読み取るべき最小のtarを検証用一時領域だけへ作成する。"""
    with tarfile.open(path, "w") as archive:
        for name, data in list(files.items()) + list(additional):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, BytesIO(data))
    return images.digest(path.read_bytes()).split(":")[1]


class RegistryTest(unittest.TestCase):
    """配布元の固定コンテンツだけを許可する。"""

    def test_expected_sources_and_dockerfiles(self):
        """Kafkaと補助イメージの固定ダイジェストを要求する。"""
        lock = images.source_lock()
        self.assertEqual(lock.keys(), images.SOURCES.keys())
        for row in lock.values():
            self.assertTrue({"index", "manifest", "config"} <= row.keys())

    def test_kafka_requires_only_locked_stages(self):
        """別stage・追加FROM・外部ベース変更は従来どおり拒否する。"""
        upstream = images.ASSETS
        source = (upstream / "kafka.Dockerfile").read_text()
        for variant in (
            source + "\n  fRoM\tunrelated",
            source.replace(" AS jre", " AS other"),
            source.replace("FROM apache/kafka:", "FROM unrelated:"),
        ):
            with (
                TemporaryDirectory() as folder,
                patch.object(images, "ASSETS", Path(folder)),
            ):
                lock = "images.lock.json"
                (Path(folder) / lock).write_bytes(
                    (upstream / lock).read_bytes()
                )
                (Path(folder) / "kafka.Dockerfile").write_text(variant)
                with self.assertRaisesRegex(
                    images.ImageError, "DOCKERFILE_LOCK_MISMATCH"
                ):
                    images.source_lock()

    def test_matches_all_bytes_and_platform(self):
        """タグを参照せず、固定index、子manifest、configを照会する。"""
        lock, files, manifest, config = fixture()
        transport = Mock(
            side_effect=[
                b'{"token":"synthetic"}',
                files["index.json"],
                manifest,
                config,
            ]
        )
        self.assertEqual(images.verify_source("kafka", lock, transport), lock)
        urls = [call.args[0] for call in transport.call_args_list]
        self.assertTrue(urls[1].endswith("/manifests/" + lock["index"]))
        self.assertTrue(urls[2].endswith("/manifests/" + lock["manifest"]))
        self.assertTrue(urls[3].endswith("/blobs/" + lock["config"]))

    def test_digest_uri_does_not_accept_different_index(self):
        """固定URIの応答が不一致なら以降の取得や暗黙の更新をしない。"""
        lock, files, _, _ = fixture()
        observed = json.loads(files["index.json"])
        observed["annotations"] = {"org.opencontainers.image.title": "test"}
        transport = Mock(
            side_effect=[
                b'{"token":"synthetic"}',
                json.dumps(observed).encode(),
            ]
        )
        with self.assertRaisesRegex(
            images.ImageError, "INDEX_DIGEST_MISMATCH"
        ):
            images.verify_source("kafka", lock, transport)
        self.assertEqual(transport.call_count, 2)

    def test_locked_jre_requires_immutable_triplet(self):
        """KafkaとそのJREの固定値を必須とする。"""
        for name in ("kafka", "jre_alpine"):
            network = Mock()
            with self.assertRaisesRegex(
                images.ImageError, "INVALID_SOURCE_LOCK"
            ):
                images.verify_source(name, {}, network)
            network.assert_not_called()

    def test_locked_jre_registry_diagnostics(self):
        """期待版からの差と、応答や各強制ピンの差を区別する。"""
        tag = images.SOURCES["jre_alpine"][2]
        version = "jdk-" + tag.split("-jre-", 1)[0].replace("_", "+")
        lock, files, manifest, config = fixture(java_version=version)
        index = files["index.json"]
        token = b'{"token":"synthetic"}'
        responses = [token, index, manifest, config]
        self.assertEqual(
            images.verify_source(
                "jre_alpine", lock, Mock(side_effect=responses)
            ),
            lock,
        )
        other = images.digest(b"different")
        cases = (
            ("INDEX_DIGEST_MISMATCH", {**lock, "index": other}, {}),
            ("INDEX_DIGEST_MISMATCH", lock, {1: b"invalid"}),
            ("AMD64_MANIFEST_MISMATCH", {**lock, "manifest": other}, {}),
            ("AMD64_MANIFEST_MISMATCH", lock, {2: b"invalid"}),
            ("CONFIG_MISMATCH", {**lock, "config": other}, {}),
            ("CONFIG_MISMATCH", lock, {3: b"invalid"}),
            ("INVALID_REGISTRY_RESPONSE", lock, {0: b'{"token":null}'}),
            (
                "INVALID_INDEX",
                {**lock, "index": images.digest(manifest)},
                {1: manifest},
            ),
        )
        for reason, row, replacements in cases:
            with self.subTest(reason=reason, replacements=replacements):
                values = [
                    replacements.get(i, response)
                    for i, response in enumerate(responses)
                ]
                with self.assertRaisesRegex(images.ImageError, f"^{reason}$"):
                    images.verify_source(
                        "jre_alpine", row, Mock(side_effect=values)
                    )

    def test_locked_jre_rejects_wrong_runtime_platform_and_update(self):
        """子manifestの表示だけでなくconfigの実体とJava版を照合。"""
        tag = images.SOURCES["jre_alpine"][2]
        version = "jdk-" + tag.split("-jre-", 1)[0].replace("_", "+")
        for arch, java, reason in (
            ("arm64", version, "PLATFORM_MISMATCH"),
            ("amd64", version + "-other", "JAVA_VERSION_MISMATCH"),
            ("amd64", None, "INVALID_REGISTRY_RESPONSE"),
        ):
            with self.subTest(arch=arch, java=java):
                lock, files, manifest, config = fixture(
                    arch=arch, java_version=java
                )
                index = files["index.json"]
                mock = Mock(
                    side_effect=[
                        b'{"token":"synthetic"}',
                        index,
                        manifest,
                        config,
                    ]
                )
                with self.assertRaisesRegex(images.ImageError, f"^{reason}$"):
                    images.verify_source("jre_alpine", lock, mock)

    def test_external_descriptor_rejected(self):
        """manifestの外部URLを信頼しない。"""
        with self.assertRaisesRegex(images.ImageError, "EXTERNAL_DESCRIPTOR"):
            images.descriptor(
                {"digest": images.digest(b"x"), "size": 1, "urls": []}
            )


class ArchiveTest(unittest.TestCase):
    """コンテナをロードせず全OCIバイトと検証境界を確認する。"""

    def test_archive_identity_and_blob_tree(self):
        """archiveとmanifestとconfigのハッシュは異なる実体。"""
        lock, files, _, _ = fixture()
        with TemporaryDirectory() as work:
            path = Path(work) / "image.tar"
            actual = pack(path, files)
            self.assertEqual(
                images.verify_archive(path, actual, lock["manifest"]),
                ("sha256:" + actual, lock["manifest"], lock["config"]),
            )
            with self.assertRaisesRegex(images.ImageError, "ARCHIVE_SHA256"):
                images.verify_archive(path, "0" * 64, lock["manifest"])
            with self.assertRaisesRegex(images.ImageError, "ARCHIVE_MANIFEST"):
                images.verify_archive(path, actual, lock["config"])
            with self.assertRaisesRegex(images.ImageError, "ARCHIVE_CONFIG"):
                images.verify_archive(
                    path, actual, lock["manifest"], "sha256:" + "0" * 64
                )

    def test_rejects_unsafe_or_incomplete_oci(self):
        """archive SHAを置き換えてもOCI構造破損を見逃さない。"""
        lock, files, _, _ = fixture()
        layer = next(
            key for key, value in files.items() if b"synthetic" in value
        )
        for content, additional, error in (
            (
                {k: v for k, v in files.items() if k != layer},
                (),
                "MISSING_ARCHIVE",
            ),
            ({**files, layer: b"changed"}, (), "BLOB_DIGEST"),
            (files, (("index.json", b"{}"),), "ARCHIVE_MEMBER"),
            (files, (("../path", b"x"),), "INVALID_ARCHIVE_PATH"),
        ):
            with self.subTest(error=error), TemporaryDirectory() as work:
                path = Path(work) / "image.tar"
                actual = pack(path, content, additional)
                with self.assertRaisesRegex(images.ImageError, error):
                    images.verify_archive(path, actual, lock["manifest"])

    def test_gzip_layer_matches_uncompressed_config_identity(self):
        """圧縮レイヤのdigestが一致しても展開時識別子を確認する。"""
        for bad_diff in (False, True):
            lock, files, _, _ = fixture(compressed=True, bad_diff=bad_diff)
            with self.subTest(bad_diff=bad_diff), TemporaryDirectory() as work:
                path = Path(work) / "image.tar"
                actual = pack(path, files)
                if bad_diff:
                    with self.assertRaisesRegex(
                        images.ImageError, "LAYER_DIFF"
                    ):
                        images.verify_archive(path, actual, lock["manifest"])
                else:
                    images.verify_archive(path, actual, lock["manifest"])

    def test_config_must_actually_be_amd64(self):
        """索引だけamd64と主張してもarm64 configは拒否する。"""
        lock, files, _, _ = fixture(arch="arm64")
        with TemporaryDirectory() as work:
            path = Path(work) / "image.tar"
            actual = pack(path, files)
            with self.assertRaisesRegex(images.ImageError, "PLATFORM"):
                images.verify_archive(path, actual, lock["manifest"])


class EngineModelTests(unittest.TestCase):
    """コンテナdとOCIの異なる識別子を混同しない。"""

    def test_linux_amd64_platform_manifest_matches_exact_archive_manifest(
        self,
    ):
        """選択manifestだけをIdとして受け入れ、configやindexは拒否する。"""
        manifest = images.digest(b"fixture manifest")
        config = images.digest(b"fixture config")
        descriptor = {
            "mediaType": images.OCI_MANIFEST,
            "digest": manifest,
            "platform": {"os": "linux", "architecture": "amd64"},
        }

        def fields(desc, ident=manifest, arch="amd64"):
            """Docker --formatのJSON 4列を作る。"""
            return "\n".join(
                json.dumps(x) for x in (desc, ident, "linux", arch)
            ).encode()

        images.verify_engine_inspection(fields(descriptor), manifest)
        images.require_manifest_descriptor(
            descriptor, manifest, platform_required=True
        )
        for value in (
            fields(None),
            fields(descriptor, ident=config),
            fields(descriptor, arch="arm64"),
            fields(descriptor | {"digest": config}),
            fields(descriptor | {"mediaType": images.OCI_INDEX}),
        ):
            with self.assertRaises(images.ImageError):
                images.verify_engine_inspection(value, manifest)
        missing = {
            key: val for key, val in descriptor.items() if key != "platform"
        }
        with self.assertRaisesRegex(
            images.ImageError, "ENGINE_MANIFEST_PLATFORM_UNVERIFIED"
        ):
            images.require_manifest_descriptor(
                missing, manifest, platform_required=True
            )


if __name__ == "__main__":
    unittest.main()
