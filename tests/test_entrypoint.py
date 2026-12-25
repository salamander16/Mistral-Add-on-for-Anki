"""Tests for the entry point's Anki-version-tolerant helpers.

Regression test for the "no settings in Tools" bug: the menu lookup must
find mw.form.menuTools (current Anki), fall back to mw.menuTools, then to a
menu-bar title search, and return None (with a visible warning at the call
site) rather than failing silently.
"""

from mistral_tutor import _find_tools_menu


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
