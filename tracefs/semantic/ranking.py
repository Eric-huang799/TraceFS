"""Small ranking preferences. Keep cosine similarity separate from the sorted score."""
import re


def query_terms(text):
    # Adjacent CJK characters avoid a tokenizer dependency for short Chinese descriptions.
    return set(re.findall(r"(?=([\u3400-\u9fff]{2}))",text))


def score(cosine,terms,caption,prefer_date):
    coverage=sum(term in caption for term in terms)/len(terms) if terms else 0
    return cosine+0.20*coverage+(0.05 if prefer_date else 0)
