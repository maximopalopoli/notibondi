from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Trip planner. Stops this close are paired in stop_transfers during the
# import, so changing it needs a new `make import`. On the 2026-12-08 feed:
# 150 m -> 251k pairs, 250 m -> 479k (median 10 per stop, max 89), 400 m -> 953k
TRANSFER_RADIUS_M = 250
# Farthest stop the planner walks to from the origin or from the destination,
# in a straight line (walk.py turns it into minutes: 700 m -> 12 min). On the
# 2026-12-08 feed a stop has a median of 29 stops within 500 m, at most 164.
# 700 and not 500 from the 10 real trips (2026-12-09): the avenue near home
# with most lines was ~700 m away, and four lines I take stop at 541-610 m
# from one end; the walk already counts double in the score
MAX_WALK_M = 700
# The same from the last bus to the destination: there no bus is waiting
# for you, so I walk farther (to the poli, 7 blocks from the 133).
# 1000 and not 700 from the real trips (2026-12-09): the poli goes from two
# buses to the 114 alone, and nothing else gets worse
END_MAX_WALK_M = 1000
# Score of a trip, in "minutes that feel like": a minute walking feels like
# two on the bus
WALK_WEIGHT = 2.0
# The walk from the last bus to where you go feels lighter than the one to
# the bus: you aren't running to catch it
END_WALK_WEIGHT = 1.5
# A minute waiting feels worse than one on the bus
WAIT_WEIGHT = 1.5
# Each change of bus, in minutes
TRANSFER_PENALTY = 10
# Taken off a change at a stop with more line numbers than the one you
# take: if you miss your bus, another one may do. Per extra number, up to
# half a change. On the 2026-12-08 feed a stop has a median of 1 number,
# p90 2, p99 5, max 15
TRANSFER_BONUS_PER_LINE = 1.0
TRANSFER_BONUS_MAX = 5.0
# The fastest and the least walking are shown besides the best score only
# if they score at most this many times as much
OPTION_MAX_COST_RATIO = 1.5
# Two-bus trips: the best this many by walking and riding alone get timed
# against the schedule (the wait at the transfer), and those are compared
TWO_BUS_CANDIDATES = 20


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The app connects as notibondi_app (reads, and writes only route_names).
    # Migrations and the data imports connect as the owner, with
    # ADMIN_DATABASE_URL; without it they use DATABASE_URL too
    database_url: str
    admin_database_url: str | None = None
    gcba_client_id: str
    gcba_client_secret: SecretStr
    gcba_base_url: str = "https://apitransporte.buenosaires.gob.ar"
    live_feeds: Literal["gcba", "fixtures", "off"] = "gcba"
    nominatim_url: str = "https://nominatim.openstreetmap.org"
    # Nominatim's policy asks for a User-Agent that says who is calling
    nominatim_user_agent: str = (
        "notibondi/0.1 (https://github.com/maximopalopoli/notibondi)"
    )
    # /docs, /redoc and /openapi.json. Off in production: Swagger loads its JS
    # from a CDN with an inline script, which a strict CSP would have to allow
    api_docs: bool = True
    # The commit the image was built from (Dockerfile ARG -> ENV GIT_SHA), so
    # /health says what is running. "dev" outside an image built with it
    git_sha: str = "dev"


# Settings are built on first call, not at import time, so importing this
# module never fails. lru_cache makes every later call return the same instance.
@lru_cache
def get_settings() -> Settings:
    return Settings()
