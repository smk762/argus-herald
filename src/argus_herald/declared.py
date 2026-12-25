"""Every variable herald reads, declared once (cortex ADR-0010). ``.env.example`` is generated from :data:`SETTINGS`,
and CI fails when the two differ::

    python -m argus_cortex.settings --env-example argus_herald.declared:SETTINGS

Read one with :func:`read`, not ``Setting.get()``: ``get()`` falls back to the Argus suite file, and herald takes
nothing from there but mint's address (``mint.base_url``). A platform token, the UI token or a deny-list path in a file
every service shares must not become herald's. :func:`read` also takes the ``env`` mapping that publishers, collectors
and the UI are handed, which may be something other than this process's environment.

Herald's own variables are ``ARGUS_HERALD_<NAME>``. Platform credentials keep the platforms' names,
``AI_AUDIT_OPSEC_DENYLIST`` is ai-code-auditor's, and mint's two are shared with argus-mint. Not declared: ``VISUAL``
and ``EDITOR``, which belong to the desktop, and what only compose reads (``compose.suite.yaml`` documents that).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from argus_cortex.peers import peer_env
from argus_cortex.settings import Setting, service_env

_QUEUE = "Config and queue"
_UI = "Review UI and notifications"
_PRIVACY = "Privacy gate"
_X = "X (Twitter)"
_DISCORD = "Discord"
_TELEGRAM = "Telegram"
_SOURCES = "GitHub and argus-mint"
_DRAFTING = "Assisted drafting (optional)"
_METRICS = "Metrics (optional)"


def _own(name: str, help: str, **kw) -> Setting:  # noqa: A002, ANN003 - Setting's own field names
    return Setting(service_env("herald", name), help, **kw)


def read(setting: Setting, env: Mapping[str, str] | None = None) -> str:
    """*setting*'s value in *env* (this process's environment when None), else its default, else "".

    Herald's own environment only, never the suite file. The value is not stripped.
    """
    env = os.environ if env is None else env
    return next((value for name in (setting.name, *setting.aliases) if (value := env.get(name))), setting.default or "")


CONFIG = _own("CONFIG", "The config file, when --config isn't given.", default="config.yaml", section=_QUEUE)
STORE = _own(
    "STORE",
    "The SQLite draft queue. Wins over the config's store.path. Compose sets it.",
    example=".argus-herald/state.sqlite",
    section=_QUEUE,
)
HEARTBEAT = _own(
    "HEARTBEAT",
    "File the watcher stamps after each poll and `argus-herald healthcheck` reads. Compose sets it. Unset: no stamp.",
    section=_QUEUE,
)

UI_TOKEN = _own(
    "UI_TOKEN",
    "Review token. Leave it unset to open http://127.0.0.1:8787/ with no login. Docker listens beyond loopback inside\n"
    "the container, so the review service refuses to start until this is set.",
    secret=True,
    section=_UI,
)
UI_SECRET = _own(
    "UI_SECRET",
    "Signs the login cookie. Unset: one is generated and kept beside the queue.",
    secret=True,
    section=_UI,
)
UI_URL = _own(
    "UI_URL",
    "Where the review UI is, for the link in notifications (none without it). A UI with no token also answers to this\n"
    "host name. Compose and the systemd units set it.",
    example="http://127.0.0.1:8787",
    section=_UI,
)
REVIEW_WEBHOOK = _own(
    "REVIEW_WEBHOOK",
    "HTTPS endpoint that receives a JSON body when drafts are waiting. HTTP is accepted only for localhost.",
    secret=True,  # a webhook's URL is usually its credential
    section=_UI,
)
DESKTOP_NOTIFY = _own(
    "DESKTOP_NOTIFY",
    "Desktop notification when drafts are waiting (notify-send, so it appears in the GNOME notification list).\n"
    "Set to 0 to stay quiet.",
    default="1",
    section=_UI,
)

# No defaults here: privacy.py treats a list someone named differently from one at its usual place.
OPSEC_DENYLIST = _own(
    "OPSEC_DENYLIST",
    "The private deny-list, one term per line, outside any repository. Approve and publish are refused without it.\n"
    "Unset: ~/.config/argus-herald/opsec-denylist.txt.",
    section=_PRIVACY,
)
AUDITOR_DENYLIST = Setting(
    "AI_AUDIT_OPSEC_DENYLIST",
    "ai-code-auditor's deny-list, enforced as well. Once named here it must exist, or approve and publish are refused.\n"
    "Unset: ~/.config/ai-code-auditor/opsec-denylist.txt, if there is one.",
    section=_PRIVACY,
)

X_API_KEY = Setting(
    "X_API_KEY",
    "OAuth 1.0a user tokens. Only needed with destinations.twitter.mode: api; the default manual mode posts through an\n"
    "Open in X link. A post that contains a URL is billed at the URL rate on the X developer console. Check the current\n"
    "price before approving those drafts.",
    secret=True,
    section=_X,
)
X_API_SECRET = Setting("X_API_SECRET", "The app's secret.", secret=True, section=_X)
X_ACCESS_TOKEN = Setting("X_ACCESS_TOKEN", "The posting account's token.", secret=True, section=_X)
X_ACCESS_TOKEN_SECRET = Setting("X_ACCESS_TOKEN_SECRET", "The posting account's token secret.", secret=True, section=_X)
DISCORD_WEBHOOK_URL = Setting(
    "DISCORD_WEBHOOK_URL", "Incoming webhook for the announcement channel.", secret=True, section=_DISCORD
)
TELEGRAM_BOT_TOKEN = Setting(
    "TELEGRAM_BOT_TOKEN",
    "Bot that is an administrator of the announcement channel.",
    secret=True,
    section=_TELEGRAM,
)
TELEGRAM_CHAT_ID = Setting("TELEGRAM_CHAT_ID", "The announcement channel.", secret=True, section=_TELEGRAM)

GITHUB_TOKEN = Setting(
    "GITHUB_TOKEN",
    "Optional. discover --check and collect use it for the rate limit; collect needs it for traffic (14-day retention)\n"
    "and star history. Fine-grained, limited to your repos: Metadata: read, Administration: read.",
    secret=True,
    section=_SOURCES,
)
MINT_URL = Setting(
    peer_env("mint"),
    "Optional: argus-mint's address, for its teasers (sources.mint). It stays here, out of the config. Unset, it is read\n"
    "from the Argus suite file (~/.config/argus/suite.env if it exists, otherwise /etc/argus/suite.env), the only value\n"
    'herald takes from there; "off" ignores the suite file\'s. Containers read /etc/argus/suite.env (compose mounts the\n'
    "directory and joins group 8120): `python -m argus_cortex.settings --container` prints the host steps.",
    section=_SOURCES,
)
MINT_POSTER_TOKEN = Setting(
    "ARGUS_MINT_POSTER_TOKEN",
    "Lets herald record a post in mint; it is accepted on that one route only. Herald's own secret: never read from the\n"
    "suite file.",
    secret=True,
    section=_SOURCES,
)

LLM_BASE_URL = _own(
    "LLM_BASE_URL",
    "A local model's OpenAI-compatible server, for drafting.backend: openai_compatible. Plain http:// is accepted only\n"
    "for this machine or the LAN.",
    example="http://127.0.0.1:11434/v1",
    section=_DRAFTING,
)
LLM_MODEL = _own("LLM_MODEL", "The model to ask. Wins over the config's drafting.model.", section=_DRAFTING)
LLM_API_KEY = _own("LLM_API_KEY", "Most local servers need no key.", secret=True, section=_DRAFTING)
GPU_COORDINATOR = Setting(
    "ARGUS_GPU_COORDINATOR",
    "Read by argus-cortex, usually from the suite file. On a GPU shared with other Argus services, each local model call\n"
    "takes a lease (gpu-tenant.yaml, kind `draft`). Off unless this or a broker URL is set; argus-cortex's other\n"
    "ARGUS_GPU_* variables apply. broker needs: pip install 'argus-herald[gpu]'",
    section=_DRAFTING,
)
ANTHROPIC_API_KEY = Setting(
    "ANTHROPIC_API_KEY",
    "Read by the Anthropic SDK, for drafting.backend: anthropic. `ant auth login` works too.",
    secret=True,
    section=_DRAFTING,
)

YOUTUBE_API_KEY = Setting(
    "YOUTUBE_API_KEY",
    "YouTube subscriber counts for collect (a Data API key; read-only public data).",
    secret=True,
    section=_METRICS,
)
DEVTO_API_KEY = Setting(
    "DEVTO_API_KEY",
    "Page views of your own dev.to articles (Settings > Extensions > DEV Community API Keys). Reactions and comments are\n"
    "public and collected without it.",
    secret=True,
    section=_METRICS,
)
CF_API_TOKEN = Setting(
    "CF_API_TOKEN",
    "Site traffic for collect, from Cloudflare Web Analytics (GraphQL Analytics API). Token permission: Account\n"
    "Analytics: read. All three CF_ variables are needed.",
    secret=True,
    section=_METRICS,
)
CF_ACCOUNT_ID = Setting("CF_ACCOUNT_ID", "The Cloudflare account.", secret=True, section=_METRICS)
CF_SITE_TAG = Setting("CF_SITE_TAG", "The site tag, from the Web Analytics snippet.", secret=True, section=_METRICS)

SETTINGS = (
    CONFIG,
    STORE,
    HEARTBEAT,
    UI_TOKEN,
    UI_SECRET,
    UI_URL,
    REVIEW_WEBHOOK,
    DESKTOP_NOTIFY,
    OPSEC_DENYLIST,
    AUDITOR_DENYLIST,
    X_API_KEY,
    X_API_SECRET,
    X_ACCESS_TOKEN,
    X_ACCESS_TOKEN_SECRET,
    DISCORD_WEBHOOK_URL,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
    GITHUB_TOKEN,
    MINT_URL,
    MINT_POSTER_TOKEN,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_API_KEY,
    GPU_COORDINATOR,
    ANTHROPIC_API_KEY,
    YOUTUBE_API_KEY,
    DEVTO_API_KEY,
    CF_API_TOKEN,
    CF_ACCOUNT_ID,
    CF_SITE_TAG,
)
