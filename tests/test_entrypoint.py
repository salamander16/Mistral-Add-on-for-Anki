"""Tests for the entry point's Anki-version-tolerant helpers.

Regression test for the "no settings in Tools" bug: the menu lookup must
find mw.form.menuTools (current Anki), fall back to mw.menuTools, then to a
menu-bar title search, and return None (with a visible warning at the call
site) rather than failing silently.
"""

from mistral_tutor import (
    _find_tools_menu,
    _make_explain_link,
    _register_config_action,
    _register_toolbar_hook,
)


class FakeMenu:
    def __init__(self):
        self.added = []

    def addAction(self, action):
        self.added.append(action)


class FakeAction:
    def __init__(self, text, menu=None):
        self._text = text
        self._menu = menu

    def text(self):
        return self._text

    def menu(self):
        return self._menu


class FakeMenuBar:
    def __init__(self, actions):
        self._actions = actions

    def actions(self):
        return self._actions


class FakeForm:
    def __init__(self, menu_tools=None):
        self.menuTools = menu_tools


class FakeMw:
    def __init__(self, form=None, menu_tools=None, menubar=None):
        self.form = form
        self.menuTools = menu_tools
        self._menubar = menubar

    def menuBar(self):
        if self._menubar is None:
            raise AttributeError("no menu bar")
        return self._menubar


def test_find_tools_menu_prefers_form_menu_tools():
    menu = FakeMenu()
    mw = FakeMw(form=FakeForm(menu), menu_tools=FakeMenu())
    assert _find_tools_menu(mw) is menu


def test_find_tools_menu_falls_back_to_mw_menu_tools():
    menu = FakeMenu()
    mw = FakeMw(form=FakeForm(None), menu_tools=menu)
    assert _find_tools_menu(mw) is menu


def test_find_tools_menu_searches_menubar_by_title():
    menu = FakeMenu()
    bar = FakeMenuBar([FakeAction("&File"), FakeAction("&Tools", menu)])
    mw = FakeMw(form=None, menu_tools=None, menubar=bar)
    assert _find_tools_menu(mw) is menu


def test_find_tools_menu_returns_none_when_missing():
    bar = FakeMenuBar([FakeAction("&File")])
    assert _find_tools_menu(FakeMw(form=None, menu_tools=None, menubar=bar)) is None
    assert _find_tools_menu(FakeMw()) is None
    assert _find_tools_menu(object()) is None


# ---------------------------------------------------------------------------
# Toolbar hook registration across Anki versions (26.11 renamed the hook)
# ---------------------------------------------------------------------------


class FakeHook:
    def __init__(self, fail=False):
        self.handlers = []
        self.fail = fail

    def append(self, handler):
        if self.fail:
            raise RuntimeError("hook error")
        self.handlers.append(handler)


class FakeHooks:
    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


def test_register_toolbar_hook_prefers_new_hook():
    new, old = FakeHook(), FakeHook()
    hooks = FakeHooks(top_toolbar_did_init_links=new, top_toolbar_did_init_append=old)
    assert _register_toolbar_hook(hooks, "new_handler", "old_handler", lambda m: None) is True
    assert new.handlers == ["new_handler"]
    assert old.handlers == []


def test_register_toolbar_hook_falls_back_to_old_hook():
    old = FakeHook()
    hooks = FakeHooks(top_toolbar_did_init_append=old)  # pre-26.11 Anki
    assert _register_toolbar_hook(hooks, "new_handler", "old_handler", lambda m: None) is True
    assert old.handlers == ["old_handler"]


def test_register_toolbar_hook_falls_back_when_new_hook_fails():
    new, old = FakeHook(fail=True), FakeHook()
    hooks = FakeHooks(top_toolbar_did_init_links=new, top_toolbar_did_init_append=old)
    warnings = []
    assert _register_toolbar_hook(hooks, "n", "o", warnings.append) is True
    assert old.handlers == ["o"]
    assert any("top_toolbar_did_init_links" in w for w in warnings)


def test_register_toolbar_hook_returns_false_when_no_hook_exists():
    assert _register_toolbar_hook(FakeHooks(), "n", "o", lambda m: None) is False
    assert _register_toolbar_hook(object(), "n", "o", lambda m: None) is False


def test_make_explain_link_uses_create_link():
    calls = []

    class FakeToolbar:
        def create_link(self, cmd, label, func, tip=None, id=None):
            calls.append((cmd, label, func, tip, id))
            return "<a>link</a>"

    def on_explain():
        pass

    link = _make_explain_link(FakeToolbar(), on_explain)
    assert link == "<a>link</a>"
    cmd, label, func, tip, link_id = calls[0]
    assert cmd == "mistral_tutor_explain"
    assert label == "Explain"
    assert func is on_explain
    assert link_id == "mistral_tutor_explain"
    assert "Ctrl+Shift+E" in tip


# ---------------------------------------------------------------------------
# Config button action (add-ons list "Config" -> our settings dialog)
# ---------------------------------------------------------------------------


class FakeAddonManager:
    def __init__(self, fail=False):
        self.registered = []
        self.fail = fail

    def setConfigAction(self, module, fn):
        if self.fail:
            raise RuntimeError("no such API")
        self.registered.append((module, fn))


class FakeMwWithAddons:
    def __init__(self, fail=False):
        self.addonManager = FakeAddonManager(fail)


def test_register_config_action_success():
    mw = FakeMwWithAddons()
    warnings = []
    assert _register_config_action(mw, "mistral_tutor", "fn", warnings.append) is True
    assert mw.addonManager.registered == [("mistral_tutor", "fn")]
    assert warnings == []


def test_register_config_action_failure_warns():
    mw = FakeMwWithAddons(fail=True)
    warnings = []
    assert _register_config_action(mw, "mistral_tutor", "fn", warnings.append) is False
    assert any("config action" in w for w in warnings)
