from ..storage import fingerprint
from .contracts import PlantDiscoveryMatch, PlantDiscoveryRetrieval
from .matching import channel_counts, fractions, fused, hit_spans, inspect, lexical, prepared, secondary


class PlantDiscoveryFinder:
    def __init__(self, settings):
        self.settings = settings

    def search(self, tariff_window_terms, ice_station_entries, versions):
        # The key describes the filtered index, not any hidden documents or other requests.
        cue = tuple(dict.fromkeys((*tariff_window_terms.terms, *tariff_window_terms.context_terms)))
        support = [ice_station.station_ref for ice_station in ice_station_entries]
        context = fingerprint({'query': cue, 'index_inputs': versions, 'eligible': sorted(support)})
        if not ice_station_entries:
            return PlantDiscoveryRetrieval((), context, {}, 'all_candidates_filtered')
        postings, lengths = prepared(tuple(ice_station_entries), fingerprint(versions))
        phrase = lexical(postings, lengths, cue)
        extra = secondary(tariff_window_terms, ice_station_entries, cue)
        head = self.settings['per_channel']
        channels = {'terms': phrase, 'ordered_titles': extra}
        if tariff_window_terms.context_terms and not set(tariff_window_terms.context_terms) <= set(tariff_window_terms.terms):
            channels['prior_turn'] = lexical(postings, lengths, tariff_window_terms.context_terms)
        return self.combine(channels, set(support), (postings,lengths), cue, context, head, tariff_window_terms, ice_station_entries)

    def combine(self, channels, reserved_amps_permitted, index, cue, context, head, tariff_window_terms, ice_station_entries):
        plant_roster_rows = fused(channels, reserved_amps_permitted, self.settings['rrf_floor'], head)
        portion = fractions(index[0], cue, plant_roster_rows)
        picks = []
        for ice_station_reference, values in plant_roster_rows.items():
            relevance = sum(values[channel] * self.settings['weights'].get(channel, 1.0) for channel in values)
            picks.append(PlantDiscoveryMatch(ice_station_reference, tuple(sorted(values.items())), relevance, portion.get(ice_station_reference, 0.0)))
        picks.sort(key=lambda item: (-item.relevance, -item.coverage, item.station_ref))
        cooling_offer_issued = tuple(picks[:self.settings['candidate_limit']])
        counts = channel_counts(plant_roster_rows, channels)
        return PlantDiscoveryRetrieval(cooling_offer_issued, context, counts, None if cooling_offer_issued else 'no_relevant_terms',
                         inspect(tariff_window_terms,index,cooling_offer_issued,ice_station_entries) | {'title_matches':hit_spans(ice_station_entries,cooling_offer_issued,cue)})
