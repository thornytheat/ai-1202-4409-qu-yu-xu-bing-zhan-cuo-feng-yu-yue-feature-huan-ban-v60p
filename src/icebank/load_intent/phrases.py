from collections import defaultdict
from unicodedata import category

from .contracts import LoadIntentLexeme, fold


def tokenize(text):
    source = []
    for position, character in enumerate(text):
        if source and (category(character).startswith('M') or character in '\ufe0f\u200d'):
            begin, _, fragment = source[-1]
            source[-1] = (begin, position + 1, fragment + character)
        else:
            source.append((position, position + 1, character))
    tokens = []
    word = []
    for start, end, fragment in source:
        for character in fold(fragment):
            alphabet = character.isascii() and character.isalnum()
            if alphabet:
                word.append((character, start, end))
                continue
            if word:
                tokens.append(LoadIntentLexeme(''.join(char for char, _, _ in word), word[0][1], word[-1][2]))
                word.clear()
            if character.isalnum() or category(character).startswith('S'):
                tokens.append(LoadIntentLexeme(character, start, end))
    if word:
        tokens.append(LoadIntentLexeme(''.join(char for char, _, _ in word), word[0][1], word[-1][2]))
    # A compatibility glyph can expand into several characters at the same offset.
    return tuple(tokens)


def token_values(text):
    return tuple(token.text for token in tokenize(text))


def match_table(tokens, rules):
    available = tuple(term.text for term in tokens)
    boundaries = [True] + [left.end <= right.start for left,right in zip(tokens,tokens[1:])] + [True]
    classes = defaultdict(dict)
    for rule in rules:
        phrase = token_values(rule.source)
        classes[len(phrase)].setdefault(phrase, []).append(rule)
    output = defaultdict(list)
    for width, phrases in classes.items():
        if not width:
            continue
        for start in range(len(available) - width + 1):
            stop = start + width
            if boundaries[start] and boundaries[stop]:
                output[start].extend((stop,rule) for rule in phrases.get(available[start:stop], ()))
    return {start:edges for start,edges in output.items() if edges}


def compile_rules(plant_roster_rows):
    active = {}
    for rule in plant_roster_rows:
        signature = (rule.scope, token_values(rule.source))
        old = active.get(signature)
        if old is None or (-rule.priority, rule.target, rule.source) < (-old.priority, old.target, old.source):
            active[signature] = rule
    return tuple(active[k] for k in sorted(active))


def rewrite_spans(tokens, rules):
    """Maximize total priority over competing and overlapping phrase replacements."""
    ice_station_hits = match_table(tokens, rules)
    best = [(0, 0, ()) for _ in range(len(tokens) + 1)]
    for cursor in range(len(tokens) - 1, -1, -1):
        alternatives = [best[cursor + 1]]
        for stop, rule in ice_station_hits.get(cursor, ()):
            score, covered, remain = best[stop]
            location = (tokens[cursor].start, tokens[stop - 1].end, rule.target)
            alternatives.append((score + rule.priority + 1, covered + stop - cursor, (location,) + remain))
        best[cursor] = min(alternatives, key=lambda option: (-option[0], -option[1], option[2]))
    return best[0][2]
