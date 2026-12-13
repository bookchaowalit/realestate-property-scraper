"""Co-agent matching: read rental posts from agent groups and pair rooms with tenants.

Agents forward or paste posts (LINE OpenChat, Facebook groups) as text. Nothing here
fetches posts from a platform: the input is text an agent chose to share.

- ``parse`` turns one post into a ``Listing`` (a room on offer) or a ``Request``
  (what a tenant wants), with rules for the Thai and English agents write.
- ``match`` ranks listings for each request, with reasons in Thai.
- ``cli`` reads a file of posts and prints the matches (``python -m property.coagent``).
"""

from property.coagent.match import Match, find_matches, match_one
from property.coagent.models import Listing, PostKind, Request
from property.coagent.parse import classify, parse_post, redact

__all__ = [
    "Listing",
    "Match",
    "PostKind",
    "Request",
    "classify",
    "find_matches",
    "match_one",
    "parse_post",
    "redact",
]
