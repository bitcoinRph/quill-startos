"""Jitsi rooms (docs/quill-0.2.md section 5.4).

``GET /api/v1/jitsi`` says whether the bot and rooms are available and on which
domains; ``POST /api/v1/jitsi/rooms`` makes a room name on the default domain.

On a public Jitsi server the room name is the only secret, so it must not be
guessable. A generated name is three words from a built-in list of 259
(about 23.7 bits) and a 5-character random suffix from a 31-symbol alphabet
(about 24.8 bits): roughly 48 bits in total. A name the caller asks for gets
an 8-character suffix (about 39.7 bits) so the name stays hard to guess too.
"""

from __future__ import annotations

import re
import secrets
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..api.deps import get_state, require_auth
from ..errors import ApiError
from ..state import AppState

WORDS = """
    acorn amber anchor apple arrow aspen atlas badger bamboo banjo barley basil beacon birch biscuit
    bison blossom bonfire breeze bridge bronze brook cactus cedar canyon carbon cherry clover cobalt
    comet copper coral cosmos cricket crystal cypress daisy dawn delta desert dolphin dragon dune
    eagle ember falcon feather fern fiddle flint forest fox galaxy garden garnet ginger glacier
    granite harbor hazel heron hickory honey horizon iris island ivory jade jasmine juniper kettle
    kite lagoon lantern lark lemon lilac linen lotus lynx maple marble meadow mellow meteor mint
    mist moss mountain nectar nickel north oak oasis olive onyx orchid otter oyster paper pebble
    pepper pine planet plum polar pond poppy prairie quartz quill rabbit raven reef ribbon river
    robin rocket saffron sage sailor sand sequoia silver sky slate solar sparrow spruce stone storm
    summit sunset swan tangerine thistle thunder tiger timber topaz tulip tundra umber valley velvet
    violet walnut willow winter wolf yarrow zephyr zinc amethyst aurora bluff cascade cinder cove
    dahlia drift echo fjord gale grove haven isle jungle kelp ledge lumen mesa nova orbit petal
    quest ridge spark tide vista wave yonder zenith apricot beryl clay dusk elm flax gem hill indigo
    jet kiwi lime mango navy opal pearl quince ruby sienna teal urchin vine wheat xenon yucca zest
    alder bay cliff dell fable glade hollow inlet knoll loch moor nook outpost pass quay rapids
    shore trail upland vale weir wood yard zone arch bell cairn dome easel flute gong harp inkwell
    jar key lute mask note oboe piano quiver reed scroll trumpet urn viola whistle xylophone yarn
    zither
""".split()

# No i, l, o, 0 or 1: a name read aloud or typed from a screen stays unambiguous.
SUFFIX_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
GENERATED_SUFFIX = 5
NAMED_SUFFIX = 8
MAX_SLUG = 30

router = APIRouter(prefix="/api/v1/jitsi", tags=["jitsi"], dependencies=[Depends(require_auth)])


def _suffix(length: int) -> str:
    return "".join(secrets.choice(SUFFIX_ALPHABET) for _ in range(length))


def slugify(name: str) -> str:
    """Lowercase letters, digits and single hyphens: safe as one URL path segment."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:MAX_SLUG].strip("-")


def room_name(name: str | None = None) -> str:
    """A random room name; ``name`` (a meeting title, say) becomes its readable prefix."""
    prefix = slugify(name or "")
    if prefix:
        return f"{prefix}-{_suffix(NAMED_SUFFIX)}"
    return "-".join(secrets.choice(WORDS) for _ in range(3)) + "-" + _suffix(GENERATED_SUFFIX)


def default_domain(state: AppState) -> str:
    domains = state.config.jitsi_domains
    chosen = str(state.settings.get("jitsi.default_domain") or "").strip().lower()
    return chosen if chosen in domains else (domains[0] if domains else "")


class RoomBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)


@router.get("")
def info(state: AppState = Depends(get_state)) -> dict[str, Any]:
    domains = list(state.config.jitsi_domains)
    return {
        "enabled": bool(domains),
        "domains": domains,
        "default_domain": default_domain(state) or None,
        "bot_name": state.config.bot_name,
    }


@router.post("/rooms")
def create_room(body: RoomBody | None = None, state: AppState = Depends(get_state)) -> dict[str, Any]:
    domain = default_domain(state)
    if not domain:
        raise ApiError(409, "jitsi_disabled", "no Jitsi domain is configured (QUILL_JITSI_DOMAINS is empty)")
    room = room_name(body.name if body else None)
    return {"domain": domain, "room": room, "url": f"https://{domain}/{room}"}


def setup(state: AppState) -> None:
    allowed = state.config.jitsi_domains

    def check(value: Any) -> str:
        text = str(value or "").strip().lower()
        if text and text not in allowed:
            raise ValueError("must be one of QUILL_JITSI_DOMAINS")
        return text

    state.settings.define("jitsi.default_domain", "", check)
