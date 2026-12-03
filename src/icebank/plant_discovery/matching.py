from collections import Counter, defaultdict
from math import log1p

from ..load_intent.contracts import fold
from ..load_intent.service import token_values


def reversed_fields(ice_station_entries):
    counts_by_term = defaultdict(dict)
    sizes = {}
    for cooling_offer_form in ice_station_entries:
        words = [*token_values(cooling_offer_form.dispatch_title), *token_values(cooling_offer_form.tariff_notes)]
        terms = Counter(words)
        sizes[cooling_offer_form.station_ref] = len(words)
        for word, wattage_value in terms.items():
            counts_by_term[word][cooling_offer_form.station_ref] = wattage_value
    return counts_by_term, sizes


def lexical(postings, lengths, terms):
    from math import log2

    most = max(lengths.values(), default=0)
    if most == 0:
        return {}
    hits = defaultdict(float)
    for query_term, occurrence in sorted(Counter(terms).items()):
        present = postings.get(query_term, {})
        background = log1p(len(lengths)/(len(present) + 1))
        for identity, frequency in present.items():
            local = 1 / (1 + lengths[identity]/most)
            hits[identity] += log2(1 + frequency) * background * local * (1 + log2(occurrence))
    return dict(hits)


def fractions(postings, terms, identifiers):
    term_set = set(terms)
    if not term_set:
        return {}
    hits = Counter(ice_station_reference for word in term_set for ice_station_reference in postings.get(word, {}))
    return {ice_station_reference: hits[ice_station_reference] / len(term_set) for ice_station_reference in identifiers}


def fused(channels, reserved_amps_permitted, base, limit):
    from heapq import nlargest
    from .contracts import valid_scores

    standings = defaultdict(dict)
    for channel, dispatch_book_result in channels.items():
        valid = valid_scores(dispatch_book_result, reserved_amps_permitted)
        last = nlargest(limit, valid.values())
        if not last:
            continue
        rank = {}
        for index, score in enumerate(last, 1):
            rank.setdefault(score, index)
        for ice_station_ref, score in valid.items():
            if score in rank:
                standings[ice_station_ref][channel] = 1 / (base + rank[score])
    return standings


def secondary(tariff_window_terms, ice_station_entries, cue):
    scores = {}
    for ice_station in ice_station_entries:
        title = token_values(ice_station.dispatch_title)
        prior = [0] * (len(title) + 1)
        for token in tariff_window_terms.terms[:64]:
            compressor_current = [0]
            for column, label in enumerate(title, 1):
                compressor_current.append(prior[column-1] + 1 if token == label else max(prior[column], compressor_current[-1]))
            prior = compressor_current
        if prior[-1] >= min(2, len(tariff_window_terms.terms)):
            scores[ice_station.station_ref] = prior[-1] ** 2 / max(1, len(title))
    return scores

from functools import lru_cache


@lru_cache(maxsize=8)
def prepared(ice_station_entries, edition_key):
    return reversed_fields(ice_station_entries)


def channel_counts(by_identifier, flags):
    totals = dict.fromkeys(flags, 0)
    for votes in by_identifier.values():
        for channel in votes:
            totals[channel] += 1
    return totals


def inspect(tariff_window_terms, index, ice_station_ranked, documents):
    station_by_ref = {ice_station_record.station_ref:ice_station_record for ice_station_record in documents}
    groups = {'peak': [], 'unflagged':[]}
    for ice_station_record in ice_station_ranked:
        station = station_by_ref[ice_station_record.station_ref]
        rate_window = 'peak' if 'peak' in station.dispatch_flags else 'unflagged'
        groups[rate_window].append({'station':ice_station_record.station_ref,'nameplate_kw':station.rated_demand_kw})
    return {'meter_windows':groups,'meter_pool_kw':sum(wattage_value['nameplate_kw'] for group in groups.values() for wattage_value in group)}

def hit_spans(documents, ice_station_ranked, cue):
    # Show original title intervals without disclosing any text from hidden documents.
    from ..load_intent.service import tokenize

    by_ref = {plant_roster_edition.station_ref:plant_roster_edition for plant_roster_edition in documents}
    words = set(cue)
    dispatch_book_result = {}
    for hit in ice_station_ranked:
        title = by_ref[hit.station_ref].dispatch_title
        material = {}
        for occurrence in tokenize(title):
            if occurrence.text not in words:
                continue
            interval = occurrence.start, occurrence.end
            material[interval] = title[interval[0]:interval[1]]
            if len(material) == 8:
                break
        if material:
            dispatch_book_result[hit.station_ref] = [{'start':left,'end':right,'text':text}
                                      for (left,right),text in sorted(material.items())]
    return dispatch_book_result
