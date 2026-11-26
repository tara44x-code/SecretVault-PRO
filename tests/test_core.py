import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import vault_core as vc  # noqa: E402


@pytest.fixture
def cfg(tmp_path):
    c = vc.VaultConfig(str(tmp_path / "data"))
    c.create("1234", "9876")
    return c


def test_unlock_roles(cfg):
    assert cfg.unlock("1234")[0] == "master"
    assert cfg.unlock("9876")[0] == "assistant"
    assert cfg.unlock("0000") is None
    # الرموز غير محفوظة كنص في ملف الإعدادات
    raw = open(cfg.path, encoding="utf-8").read()
    assert "1234" not in raw and "9876" not in raw


def test_codes_must_differ(tmp_path):
    with pytest.raises(vc.VaultError):
        vc.VaultConfig(str(tmp_path / "x")).create("1234", "1234")


@pytest.mark.parametrize("size", [0, 10, vc.CHUNK_SIZE, vc.CHUNK_SIZE * 2 + 7])
def test_roundtrip(cfg, tmp_path, size):
    role, dek = cfg.unlock("1234")
    v = vc.Vault(cfg, role, dek)
    src = tmp_path / "photo.jpg"
    data = os.urandom(size)
    src.write_bytes(data)
    fid = v.add_file(str(src))
    assert v.info(fid)["cat"] == "Images"
    blob = open(os.path.join(v.blobs, fid), "rb").read()
    assert size < 16 or data[:16] not in blob
    assert v.read_bytes(fid) == data
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "photo.jpg").write_bytes(b"existing")
    p = v.export(fid, str(out_dir))
    assert p.endswith("photo (1).jpg")
    assert open(p, "rb").read() == data
    assert (out_dir / "photo.jpg").read_bytes() == b"existing"
    assert fid not in v.index


def test_truncation_detected(cfg, tmp_path):
    role, dek = cfg.unlock("1234")
    v = vc.Vault(cfg, role, dek)
    src = tmp_path / "a.bin"
    src.write_bytes(os.urandom(vc.CHUNK_SIZE * 2 + 5))
    fid = v.add_file(str(src))
    path = os.path.join(v.blobs, fid)
    raw = open(path, "rb").read()
    open(path, "wb").write(raw[: len(raw) - (5 + 16 + 4)])  # احذف القطعة الأخيرة
    with pytest.raises(vc.CorruptFileError):
        v.read_bytes(fid)


def test_vaults_isolated_and_reload(cfg, tmp_path):
    _, mdek = cfg.unlock("1234")
    _, adek = cfg.unlock("9876")
    m = vc.Vault(cfg, "master", mdek)
    src = tmp_path / "doc.pdf"
    src.write_bytes(b"secret")
    m.add_file(str(src))
    a = vc.Vault(cfg, "assistant", adek)
    assert a.list() == []
    cfg2 = vc.VaultConfig(cfg.dir)
    m2 = vc.Vault(cfg2, "master", cfg2.unlock("1234")[1])
    assert [x[1]["name"] for x in m2.list()] == ["doc.pdf"]


def test_change_codes(cfg, tmp_path):
    _, mdek = cfg.unlock("1234")
    a = vc.Vault(cfg, "assistant", cfg.unlock("9876")[1])
    src = tmp_path / "x.txt"
    src.write_bytes(b"decoy")
    fid = a.add_file(str(src))
    with pytest.raises(vc.VaultError):
        cfg.change_code("master", "9876", mdek)
    cfg.change_code("assistant", "5555", cfg.assistant_dek(mdek))
    cfg.change_code("master", "4444", mdek)
    assert cfg.unlock("1234") is None and cfg.unlock("9876") is None
    role, adek = cfg.unlock("5555")
    assert role == "assistant"
    assert vc.Vault(cfg, role, adek).read_bytes(fid) == b"decoy"
    assert cfg.unlock("4444")[0] == "master"


def test_lockout(cfg):
    for _ in range(vc.FREE_ATTEMPTS - 1):
        cfg.register_failure()
    assert cfg.lockout_remaining() == 0
    cfg.register_failure()
    assert 25 < cfg.lockout_remaining() <= 30
    cfg.register_success()
    assert cfg.lockout_remaining() == 0


def test_intruders(cfg):
    cfg.record_intruder(3, b"\xff\xd8jpeg")
    cfg.record_intruder(4, None)
    _, mdek = cfg.unlock("1234")
    log = cfg.read_intruders(mdek)
    assert len(log) == 2
    assert {e["attempts"] for e in log} == {3, 4}
    assert any(e["photo"] == b"\xff\xd8jpeg" for e in log)


def test_temp_wipe_and_backup(cfg, tmp_path):
    _, mdek = cfg.unlock("1234")
    v = vc.Vault(cfg, "master", mdek)
    src = tmp_path / "v.mp4"
    src.write_bytes(b"video")
    fid = v.add_file(str(src))
    p = v.decrypt_to_temp(fid)
    assert open(p, "rb").read() == b"video"
    assert vc.wipe_temp(cfg.dir) == 0
    assert not os.path.exists(p)
    n = cfg.backup(str(tmp_path / "b.zip"))
    assert n >= 4


def test_helpers():
    assert vc.category_for("A.MKV") == "Videos"
    assert vc.category_for("noext") == "Files"
    assert vc.safe_filename('a:b?.txt') == "a_b_.txt"
