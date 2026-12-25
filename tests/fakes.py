"""Duck-typed fakes for Anki objects and the OS keychain.

Any key-like strings used with these fakes are explicitly fake.
"""


class FakeKeyring:
    """In-memory keyring backend. ``fail=True`` simulates a machine without
    an OS keychain backend (get/set raise)."""

    def __init__(self, store=None, fail=False):
        self.store = store if store is not None else {}
        self.fail = fail

    def get_password(self, service, username):
        if self.fail:
            raise RuntimeError("no keychain backend available")
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        if self.fail:
            raise RuntimeError("no keychain backend available")
        self.store[(service, username)] = password


class FakeNote:
    """Duck-typed stand-in for anki.notes.Note."""

    def __init__(self, tags=(), fields=None, note_type=None):
        self.tags = list(tags)
        self._fields = dict(fields or {})
        self._note_type = note_type if note_type is not None else {"name": "Basic", "type": 0}

    def note_type(self):
        return self._note_type

    def __getitem__(self, field_name):
        if field_name not in self._fields:
            raise KeyError(field_name)
        return self._fields[field_name]


class FakeCard:
    """Duck-typed stand-in for anki.cards.Card. ``question``/``answer``
    return the *rendered* sides, like Anki does."""

    def __init__(self, question, answer, note, card_id=1, did=1):
        self._question = question
        self._answer = answer
        self._note = note
        self.id = card_id
        self.did = did

    def question(self):
        return self._question

    def answer(self):
        return self._answer

    def note(self):
        return self._note
