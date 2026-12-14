from boardpad.input import InputSession, RecordingBackend


def make():
    b = RecordingBackend()
    return b, InputSession(b)


def test_subpixel_motion_accumulates():
    b, s = make()
    for _ in range(4):
        s.move(0.3, -0.3)
    assert b.events == [("move", 1, -1)]  # 1.2 -> 1, remainder kept
    s.move(0.8, -0.8)
    assert b.events[-1] == ("move", 1, -1)  # 0.2 + 0.8 = 1.0


def test_scroll_quantum():
    b, s = make()
    b.scroll_quantum = 120
    s.scroll(0, 100)
    assert b.events == []
    s.scroll(0, 30)
    assert b.events == [("scroll", 0, 120)]


def test_plain_char_types_text_and_command_chord_uses_keys():
    b, s = make()
    s.tap("A")
    s.tap("c", ["ctrl"])
    assert b.events == [
        ("text", "A"),
        ("key", "ctrl", True), ("key", "c", True), ("key", "c", False), ("key", "ctrl", False),
    ]


def test_shift_only_char_is_still_text():
    b, s = make()
    s.tap("!", ["shift"])
    assert b.events == [("text", "!")]


def test_named_key_with_mods_and_held_modifier_not_repressed():
    b, s = make()
    s.modifier("alt", True)
    s.tap("tab", ["alt", "shift"])
    assert b.events == [
        ("key", "alt", True),
        ("key", "shift", True), ("key", "tab", True), ("key", "tab", False), ("key", "shift", False),
    ]
    s.tap("x")  # Alt is physically held -> must go through the key path, not text
    assert b.events[-2:] == [("key", "x", True), ("key", "x", False)]


def test_bare_modifier_tap():
    b, s = make()
    s.tap("meta")
    assert b.events == [("key", "meta", True), ("key", "meta", False)]


def test_release_all_releases_everything_once():
    b, s = make()
    s.button("left", True)
    s.button("left", True)  # duplicate ignored
    s.modifier("ctrl", True)
    s.release_all()
    assert b.events == [("button", "left", True), ("key", "ctrl", True),
                        ("button", "left", False), ("key", "ctrl", False)]
    s.release_all()
    assert len(b.events) == 4


def test_click_releases_held_button_first():
    b, s = make()
    s.button("left", True)
    s.click("left", 2)
    assert b.events == [("button", "left", True), ("button", "left", False), ("click", "left", 2)]


def test_unknown_key_rejected():
    import pytest

    b, s = make()
    with pytest.raises(ValueError):
        s.tap("notakey")
    with pytest.raises(ValueError):
        s.modifier("hyper", True)


def test_type_text_from_the_phone_keyboard():
    b, s = make()
    s.type_text("héllo 👍🏽‍\x07")  # control characters are dropped, joiners kept
    assert b.events == [("text", "héllo 👍🏽‍")]
    b.events.clear()
    s.type_text("\x00\n")
    assert b.events == []


def test_type_text_with_a_command_modifier_held_becomes_shortcuts():
    b, s = make()
    s.modifier("ctrl", True)
    s.type_text("cv")
    s.modifier("ctrl", False)
    assert b.events == [("key", "ctrl", True), ("key", "c", True), ("key", "c", False),
                        ("key", "v", True), ("key", "v", False), ("key", "ctrl", False)]
    b.events.clear()
    s.modifier("shift", True)  # shift alone: still plain text
    s.type_text("A")
    assert b.events == [("key", "shift", True), ("text", "A")]
