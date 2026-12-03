import pytest

from boardpad import crypto
from boardpad.config import DEFAULT_SETTINGS, Config, DeviceStore, clean_settings


def _pair(psk_client=b"ABCDEFGH", psk_server=b"ABCDEFGH"):
    ssk, spk = crypto.new_keypair()
    csk, cpk = crypto.new_keypair()
    hello, complete = crypto.client_handshake_start("pair", csk, cpk)
    reply, server_ch = crypto.server_handshake(hello, ssk, spk, crypto.b64d(hello["pub"]), psk_server)
    client_ch = complete(reply, psk_client)
    return client_ch, server_ch


def test_roundtrip_both_directions_and_counters():
    c, s = _pair()
    for i in range(3):
        assert s.open(c.seal(["m", i, -i])) == ["m", i, -i]
        assert c.open(s.seal(["p", i])) == ["p", i]


def test_wrong_pairing_code_fails():
    c, s = _pair(psk_client=b"ABCDEFGH", psk_server=b"ABCDEFGJ")
    with pytest.raises(crypto.HandshakeError):
        s.open(c.seal(["pair", {}]))


def test_replay_and_reorder_rejected():
    c, s = _pair()
    f1, f2 = c.seal(["a"]), c.seal(["b"])
    with pytest.raises(crypto.HandshakeError):
        s.open(f2)  # out of order
    c2, s2 = _pair()
    f = c2.seal(["a"])
    s2.open(f)
    with pytest.raises(crypto.HandshakeError):
        s2.open(f)  # replay


def test_conn_with_unknown_client_key_fails_and_pinning():
    ssk, spk = crypto.new_keypair()
    csk, cpk = crypto.new_keypair()
    _, attacker_pk = crypto.new_keypair()
    hello, complete = crypto.client_handshake_start("conn", csk, cpk, "dev1")
    # server believes the device has a different public key
    reply, s = crypto.server_handshake(hello, ssk, spk, attacker_pk)
    c = complete(reply)
    with pytest.raises(crypto.HandshakeError):
        s.open(c.seal(["auth"]))
    with pytest.raises(crypto.HandshakeError):
        complete(reply, pinned_spk=b"x" * 32)


def test_low_order_point_rejected():
    ssk, spk = crypto.new_keypair()
    hello = {"t": "conn", "v": 1, "id": "x", "ce": crypto.b64e(bytes(32))}
    with pytest.raises(crypto.HandshakeError):
        crypto.server_handshake(hello, ssk, spk, bytes(32))


def test_pairing_code_format():
    code = crypto.new_pairing_code()
    assert len(code) == 8 and all(ch in crypto.PAIR_ALPHABET for ch in code)
    assert crypto.normalize_code(" k7qm-3xpd ") == "K7QM3XPD"
    assert crypto.format_code("K7QM3XPD") == "K7QM-3XPD"


def test_config_identity_persists(tmp_path):
    a = Config(tmp_path)
    b = Config(tmp_path)
    assert a.server_pk == b.server_pk and len(a.server_sk) == 32
    assert a.mdns_host.startswith("boardpad-") and a.mdns_host.endswith(".local")


def test_device_store_add_replace_remove_and_external_reload(tmp_path):
    st = DeviceStore(tmp_path)
    d1 = st.add("phone", b"\x01" * 32, "iPhone")
    d2 = st.add("Phone", b"\x02" * 32)  # same name (case-insensitive) replaces
    assert [d["id"] for d in st.devices] == [d2["id"]]
    other = DeviceStore(tmp_path)  # e.g. `boardpad remove` in another terminal
    assert other.remove(d2["id"])
    assert st.reload() is True and st.devices == []
    assert st.get(d1["id"]) is None


def test_settings_validation(tmp_path):
    assert clean_settings({"sensitivity": 99, "acceleration": -1, "haptics": "yes", "evil": 1,
                           "natural_scroll": False, "scroll_speed": float("nan")}) == {
        "sensitivity": 6.0, "acceleration": 0.0, "natural_scroll": False}
    st = DeviceStore(tmp_path)
    d = st.add("phone", b"\x01" * 32)
    s = st.update_settings(d["id"], {"sensitivity": 2.5})
    assert s["sensitivity"] == 2.5 and s["inertia"] == DEFAULT_SETTINGS["inertia"]


def test_ip_hint_in_code():
    for ip, octet in [("192.168.1.0", 0), ("192.168.1.37", 37), ("10.0.0.255", 255)]:
        code = crypto.new_pairing_code(ip)
        assert len(code) == 8 and crypto.decode_ip_hint(code) == octet
    for _ in range(50):  # no address -> a hint the phone ignores
        assert crypto.decode_ip_hint(crypto.new_pairing_code(None)) is None
    assert len({crypto.new_pairing_code("192.168.1.5")[:6] for _ in range(50)}) == 50  # secret part is random
