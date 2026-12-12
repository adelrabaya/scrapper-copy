"""Target markets - the one place countries and cities live for every scraper.

JobSpy (Indeed/Glassdoor) and LinkedIn run one query per entry of queries():
deep markets are split per city so each city gets its own result cap, which
multiplies unique listings instead of re-targeting the same country-wide top N.
The per-source ledgers and dedupe_sources.py absorb the overlap. Google Jobs
(SerpApi) stays country-level and capped at 8 by the free tier.

Self-check: python markets.py
"""

COUNTRIES = ["germany", "netherlands", "sweden", "denmark", "finland", "norway",
             "austria", "estonia", "latvia", "lithuania", "czechia", "poland"]

# Deep markets, queried per city. Anything not listed is one country-wide
# query - volume there is too low to hit the per-query result cap.
CITIES = {
    "germany": ["Berlin", "Munich", "Hamburg", "Leipzig", "Cologne",
                "Frankfurt", "Stuttgart", "Hanover"],
    "netherlands": ["Amsterdam", "Eindhoven"],
    "sweden": ["Stockholm", "Gothenburg"],
    "denmark": ["Copenhagen", "Aarhus"],
    "finland": ["Helsinki", "Tampere"],
    "poland": ["Warsaw", "Krakow", "Wroclaw"],
}

# SerpApi free tier: 250 searches/month at one call per location, so 8 max.
# Excluded from this source only: Norway (low frontend volume, mostly
# Norwegian-language requirements), Lithuania, Latvia, Poland.
GOOGLE_JOBS_COUNTRIES = ["Germany", "Netherlands", "Sweden", "Denmark",
                         "Finland", "Estonia", "Austria", "Czechia"]


def city_queries():
    """Tier 1: (country, "City, Country") for every split market."""
    return [(c, f"{city}, {c.title()}") for c in COUNTRIES if c in CITIES for city in CITIES[c]]


def country_queries():
    """Tier 2: (country, country) for markets queried country-wide."""
    return [(c, c) for c in COUNTRIES if c not in CITIES]


def queries():
    """Every (country, location) pair a full scrape runs."""
    return city_queries() + country_queries()


if __name__ == "__main__":
    q = queries()
    assert ("germany", "Berlin, Germany") in q and ("austria", "austria") in q
    assert len(city_queries()) == 19 and len(country_queries()) == 6 and len(q) == 25
    assert "hungary" not in COUNTRIES
    assert set(CITIES) <= set(COUNTRIES) and len(GOOGLE_JOBS_COUNTRIES) == 8
    assert {c.lower() for c in GOOGLE_JOBS_COUNTRIES} <= set(COUNTRIES)
    print("self-check ok")
