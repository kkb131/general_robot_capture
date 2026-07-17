from host.adb_util import parse_devices, parse_reverse_list


def test_parse_devices():
    out = """List of devices attached
R3CX70XXXXX\tdevice
emulator-5554\tunauthorized
"""
    got = parse_devices(out)
    assert got == [{"serial": "R3CX70XXXXX", "state": "device"},
                   {"serial": "emulator-5554", "state": "unauthorized"}]


def test_parse_devices_daemon_noise():
    out = """* daemon not running; starting now at tcp:5037
* daemon started successfully
List of devices attached
ABC\tdevice
"""
    assert parse_devices(out) == [{"serial": "ABC", "state": "device"}]


def test_parse_reverse_list_old_and_new_format():
    out = """(reverse) UsbFfs tcp:8765 tcp:8765
R3CX70XXXXX tcp:8443 tcp:8443
"""
    got = parse_reverse_list(out)
    assert {"serial": "reverse", "remote": "tcp:8765",
            "local": "tcp:8765"} in got
    assert {"serial": "R3CX70XXXXX", "remote": "tcp:8443",
            "local": "tcp:8443"} in got


def test_parse_empty():
    assert parse_devices("") == []
    assert parse_reverse_list("") == []
