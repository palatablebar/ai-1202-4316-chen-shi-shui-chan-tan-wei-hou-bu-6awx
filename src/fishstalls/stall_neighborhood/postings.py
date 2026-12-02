from collections import Counter, defaultdict
from math import log1p
import re
import unicodedata


UNIT = re.compile(r'[\u3400-\u9fff]+|[^\W_]+', re.UNICODE)


def searchable(value):
    return unicodedata.normalize('NFKC', value).casefold()


def fragments(value):
    bits = []
    for word in UNIT.findall(searchable(value)):
        bits.append(word)
        if all('\u3400' <= ch <= '\u9fff' for ch in word):
            bits.extend(word[i:i+2] for i in range(len(word) - 1))
    return bits


from math import atan, log, pi


class Postings:
    def __init__(self, rows):
        self.documents, self.display, self.tags = {}, {}, {}
        self.language_models = {}
        self.collection = Counter()
        self.token_total = 0
        for supplied in rows:
            ref = supplied['key']
            headline = searchable(supplied['label'])
            content = searchable(supplied['body'])
            classifications = tuple(searchable(term) for term in supplied['tags'])
            self.documents[ref] = supplied
            self.display[ref] = headline,content
            self.tags[ref] = classifications
            distribution = Counter(fragments(content))
            distribution.update(fragments(headline)*3)
            for noun in classifications:
                distribution.update(fragments(noun)*2)
            mass = sum(distribution.values())
            self.language_models[ref] = (mass,distribution)
            self.collection.update(distribution)
            self.token_total += mass

    def lexical(self, terms, eligible):
        lexicon = sorted({symbol for phrase in terms for symbol in fragments(phrase) if symbol in self.collection})
        if len(lexicon) == 0:
            return {}
        prior = {symbol:self.collection[symbol]/self.token_total for symbol in lexicon}
        weights = {}
        for candidate in eligible:
            length, distribution = self.language_models[candidate]
            if all(distribution[token] == 0 for token in lexicon):
                continue
            # Score the log-likelihood ratio against the background model.
            log_odds = 0.0
            strength = 40.0
            for token in lexicon:
                upper = distribution[token] + strength*prior[token]
                lower = (length+strength)*prior[token]
                log_odds += log(upper/lower)
            weights[candidate] = 0.5 + atan(log_odds)/pi
        return weights

    def eligible(self, negative):
        denied = {name for name, fields in self.display.items()
                  if any(any(term in field for field in (*fields, *self.tags[name])) for term in negative)}
        return self.documents.keys() - denied

    def matched(self, name, terms):
        title, detail = self.display[name]
        return tuple(term for term in terms if term in title or term in detail or term in self.tags[name])

    def secondary(self, terms, eligible):
        ranked = {}
        for identity in eligible:
            subject, caption = self.display[identity]
            evidence = [word for word in terms if word == identity or word in self.tags[identity]]
            if evidence:
                ranked[identity] = 1 + sum(len(word) for word in evidence)
                continue
            anchor = sum(len(term) for term in terms if term in subject)
            if anchor:
                ranked[identity] = 0.25 * anchor
        return ranked


def rank_fuse(channels, cap):
    ledger = defaultdict(list)
    for label, raw in channels.items():
        ranked = sorted((name for name in raw if raw[name] > 0), key=lambda name: (-raw[name], name))
        for rank, name in enumerate(ranked[:cap], 1):
            ledger[name].append((label, 1.0 / (28 + rank)))
    return {name: (sum(score for _, score in evidence), tuple(lane for lane, _ in evidence))
            for name, evidence in ledger.items()}


def business_hours(place, start, end, changeover):
    services = place['fields']
    gap = 60 * max(changeover,services['clean_buffer'])
    seat, leave = max(start,place['opens']+gap), min(end,place['closes']-gap)
    hours = (leave-seat)/3600
    return hours if hours >= services['min_hours'] else 0


def domain_lane(postings, intent, candidates):
    trade = intent.facts.get('kind')
    power, budget = intent.facts.get('power_w'), intent.facts.get('budget')
    start, end = intent.facts.get('start'), intent.facts.get('end')
    courtesy = intent.facts.get('market_buffer')
    if any(type(value) not in (int,float) for value in (power,budget,start,end,courtesy)) or budget < 0:
        return {}
    suitable = {}
    for stall_id in candidates:
        listing = postings.documents[stall_id]
        fixtures = listing['fields']
        if trade not in fixtures['seller_accepts'] or fixtures['power_w'] < power or fixtures['stall_fee'] > budget:
            continue
        if intent.facts.get('needs_water') is True and fixtures['water'] is False:
            continue
        fit = business_hours(listing,start,end,courtesy)
        if fit:
            suitable[stall_id] = fit / (1 + fixtures['stall_fee']/(1+budget))
    return suitable
