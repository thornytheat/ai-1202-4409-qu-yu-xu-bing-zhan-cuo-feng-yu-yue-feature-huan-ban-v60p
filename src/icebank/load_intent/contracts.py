from dataclasses import dataclass
import unicodedata

from ..storage import Problem, key, whole


def fold(text):
    return unicodedata.normalize('NFKC', text).casefold()


@dataclass(frozen=True)
class LoadIntentLexeme:
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class LoadIntentAlias:
    source: str
    target: str
    priority: int
    scope: str

    @classmethod
    def read(cls, cooling_offer_form):
        if not isinstance(cooling_offer_form, dict):
            raise Problem('invalid_alias', 'alias entries must be objects')
        source = ' '.join(fold(key(cooling_offer_form.get('source'), 'source')).split())
        reserved_amps_target = ' '.join(fold(key(cooling_offer_form.get('target'), 'target')).split())
        if source == reserved_amps_target:
            raise Problem('identity_alias', source)
        priority = whole(cooling_offer_form.get('priority', 0), 'priority', 0, 999)
        scope = key(cooling_offer_form.get('scope', '*'), 'scope')
        return cls(source, reserved_amps_target, priority, scope)


@dataclass(frozen=True)
class LoadIntentInquiry:
    text: str
    terms: tuple[str, ...]
    context_terms: tuple[str, ...]
    anchors: tuple[str, ...]
    excluded: tuple[str, ...]
    replacements: tuple[tuple[int, int, str], ...]
    edition: dict
    continuation: bool = False
