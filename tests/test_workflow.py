import json
from datetime import UTC, datetime, timedelta

import pytest

from argus_herald.config import Destination, load_config
from argus_herald.models import APPROVED, HANDED_OFF, PENDING, PUBLISHED, Draft
from argus_herald.platforms import (
    DiscordPublisher,
    PatreonPublisher,
    TwitterPublisher,
    load_publishers,
)
from argus_herald.privacy import load_gate
from argus_herald.store import Store
from argus_herald.workflow import (
    BASELINE_KEY,
    ReviewError,
    approve,
    attach_media,
    confirm,
    desktop_notice,
    poll,
    publish_draft,
    rebaseline,
    reject,
    reminder_due,
)


class FakeHttp:
    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = []

    def request(self, method, url, body=None, headers=None):
        self.calls.append((method, url, body, headers or {}))
        key = (method, url.split("?", 1)[0])
        if key in self.payloads:
            status, payload = self.payloads[key]
            if isinstance(payload, bytes):
                return status, payload
            return status, json.dumps(payload).encode()
        return 404, b"{}"


def project_json(*versions, yanked=()):
    releases = {}
    for index, version in enumerate(versions):
        releases[version] = [
            {
                "yanked": version in yanked,
                "upload_time_iso_8601": f"2026-01-{index + 1:02d}T00:00:00Z",
            }
        ]
    latest = versions[-1]
    return {
        "info": {
            "name": "argus-atlas",
            "version": latest,
            "summary": "Bake tiles",
            "author": "smk762",
            "yanked": False,
            "project_urls": {"Homepage": "https://example.com/atlas"},
        },
        "releases": releases,
    }


def routes(*versions, yanked=()):
    body = project_json(*versions, yanked=yanked)
    found = {
        ("GET", "https://pypi.org/pypi/argus-atlas/json"): (200, body),
    }
    for version in versions:
        found[("GET", f"https://pypi.org/pypi/argus-atlas/{version}/json")] = (200, body)
    return found


def config(tmp_path, enabled=("twitter", "patreon")):
    destinations = {}
    for name in ("twitter", "discord", "telegram", "patreon"):
        item = {"enabled": name in enabled}
        if name == "twitter":
            item["username"] = "dragonhound3"
        if name == "patreon":
            item["name"] = "AtlasRealms"
            item["url"] = "https://www.patreon.com/c/AtlasRealms"
        destinations[name] = item
    path = tmp_path / "config.yaml"
    path.write_text(
        "pypi:\n  user: dragonhound_dev\n  projects: [argus-atlas]\n"
        "destinations:\n"
        + "\n".join(
            f"  {name}:\n    enabled: {'true' if item['enabled'] else 'false'}"
            + (f"\n    username: {item['username']}" if "username" in item else "")
            + (f"\n    name: {item['name']}" if "name" in item else "")
            + (f"\n    url: {item['url']}" if "url" in item else "")
            for name, item in destinations.items()
        ),
        encoding="utf-8",
    )
    loaded = load_config(path)
    loaded.store_path = tmp_path / "state.sqlite"
    return loaded


def publishers():
    by_id = {item.id: item for item in load_publishers()}
    return [by_id["twitter"], by_id["patreon"]]


def test_builtin_platforms_are_the_four_starters():
    assert [item.id for item in load_publishers()] == [
        "twitter",
        "discord",
        "telegram",
        "patreon",
    ]


def test_first_poll_baselines_and_the_next_poll_drafts(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("0.1.0"))
    first = poll(cfg, store, http, publishers())
    assert [event.kind for event in first] == ["baseline"]
    assert store.list_drafts() == []

    http.payloads = routes("0.1.0", "0.2.0")
    second = poll(cfg, store, http, publishers())
    assert [event.kind for event in second] == ["draft"]
    drafts = store.list_drafts()
    assert [(draft.platform, draft.status) for draft in drafts] == [
        ("twitter", "pending"),
        ("patreon", "pending"),
    ]
    assert drafts[0].body.endswith("https://pypi.org/project/argus-atlas/0.2.0/")
    assert "Bake tiles" in drafts[0].body

    third = poll(cfg, store, http, publishers())
    assert third == []
    store.close()


def test_yanked_versions_are_not_drafted(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("0.1.0"))
    poll(cfg, store, http, publishers())
    http.payloads = routes("0.1.0", "0.2.0", yanked={"0.2.0"})
    events = poll(cfg, store, http, publishers())
    assert [(event.kind, event.detail) for event in events] == [("skip", "yanked")]
    assert store.list_drafts() == []
    store.close()


def test_publish_requires_approval_and_patreon_is_a_handoff(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("0.1.0"))
    poll(cfg, store, http, publishers())
    http.payloads = routes("0.1.0", "0.2.0")
    poll(cfg, store, http, publishers())
    patreon = next(draft for draft in store.list_drafts() if draft.platform == "patreon")
    twitter = next(draft for draft in store.list_drafts() if draft.platform == "twitter")
    with pytest.raises(ReviewError, match="Approve"):
        publish_draft(store, PatreonPublisher(), patreon, {}, http, gate=load_gate({}))
    approve(store, PatreonPublisher(), patreon.id, None, gate=load_gate({}))
    result = publish_draft(store, PatreonPublisher(), store.get(patreon.id), {}, http, gate=load_gate({}))
    assert result.handed_off is True
    assert store.get(patreon.id).status == HANDED_OFF
    assert http.calls[-1][0] == "GET"

    approve(store, TwitterPublisher(), twitter.id, None, gate=load_gate({}))
    http.payloads[("POST", "https://api.x.com/2/tweets")] = (
        201,
        {"data": {"id": "99"}},
    )
    env = {
        "X_API_KEY": "k",
        "X_API_SECRET": "s",
        "X_ACCESS_TOKEN": "t",
        "X_ACCESS_TOKEN_SECRET": "ts",
    }
    posted = publish_draft(store, TwitterPublisher("api"), store.get(twitter.id), env, http, gate=load_gate({}))
    assert posted.external_id == "99"
    assert store.get(twitter.id).status == PUBLISHED
    method, url, _body, headers = http.calls[-1]
    assert method == "POST"
    assert url == "https://api.x.com/2/tweets"
    assert headers["Authorization"].startswith("OAuth ")
    store.close()


def test_rejected_draft_is_not_pending(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("1"))
    poll(cfg, store, http, publishers())
    http.payloads = routes("1", "2")
    poll(cfg, store, http, publishers())
    draft = store.list_drafts()[0]
    reject(store, draft.id, "not this one")
    assert store.get(draft.id).status != PENDING
    with pytest.raises(ReviewError):
        approve(store, TwitterPublisher(), draft.id, None, gate=load_gate({}))
    store.close()


def test_discord_webhook_must_be_discord():
    publisher = DiscordPublisher()
    draft = store_draft_like()
    with pytest.raises(ValueError, match="Discord"):
        publisher.publish(draft, {"DISCORD_WEBHOOK_URL": "https://example.com/hook"}, FakeHttp({}))


def store_draft_like():
    from argus_herald.models import Draft

    return Draft(
        id=1,
        project="demo",
        version="1",
        platform="discord",
        title="demo 1",
        body="hello",
        link="https://pypi.org/project/demo/1/",
        status=APPROVED,
        edited=False,
        created_at="",
        updated_at="",
        note=None,
        external_id=None,
        error=None,
    )


def test_destination_round_trip_unused():
    assert Destination(enabled=False).enabled is False


def test_desktop_notice_groups_a_release_and_includes_the_review_url():
    first = store_draft_like()
    second = Draft(
        id=2,
        project="demo",
        version="1",
        platform="twitter",
        title="",
        body="tweet",
        link=first.link,
        status=PENDING,
        edited=False,
        created_at="",
        updated_at="",
        note=None,
        external_id=None,
        error=None,
    )
    notice = desktop_notice([first, second], "http://127.0.0.1:8787/")
    assert notice is not None
    summary, body = notice
    assert summary == "2 drafts waiting"
    assert body == "demo 1\nhttp://127.0.0.1:8787/"
    assert desktop_notice([], "") is None
    still = desktop_notice([first], "http://127.0.0.1:8787/", still_waiting=True)
    assert still is not None
    assert still[0] == "Draft still waiting"


def test_reminder_is_due_after_24_hours():
    now = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
    assert reminder_due(None, now) is True
    assert reminder_due("not-a-date", now) is True
    recent = (now - timedelta(hours=23, minutes=59)).isoformat()
    assert reminder_due(recent, now) is False
    due = (now - timedelta(hours=24)).isoformat()
    assert reminder_due(due, now) is True


def test_rebaseline_marks_new_versions_seen_so_poll_drafts_nothing(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("0.1.0"))
    poll(cfg, store, http, publishers())

    http.payloads = routes("0.1.0", "0.2.0", "0.3.0")
    events = rebaseline(cfg, store, http)
    assert [(event.kind, event.version) for event in events] == [("baseline", "0.3.0")]
    assert "2 newly marked seen" in events[0].detail
    assert store.get_meta(BASELINE_KEY)
    assert poll(cfg, store, http, publishers()) == []
    assert store.list_drafts() == []

    http.payloads = routes("0.1.0", "0.2.0", "0.3.0", "0.4.0")
    assert [event.version for event in poll(cfg, store, http, publishers())] == ["0.4.0"]
    store.close()


def test_rebaseline_rejects_untracked_projects_and_skips_meta_on_error(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    with pytest.raises(ReviewError, match="Not tracked: argus-nope"):
        rebaseline(cfg, store, FakeHttp({}), ["argus-nope"])
    events = rebaseline(cfg, store, FakeHttp({}), ["Argus_Atlas"])
    assert [event.kind for event in events] == ["error"]
    assert store.get_meta(BASELINE_KEY) is None
    store.close()


def test_reject_pending_only_touches_pending_rows(tmp_path):
    store = Store(tmp_path / "state.sqlite")
    ids = [
        store.add_draft(project="p", version=v, platform="twitter", title="", body="b", link="l")[0]
        for v in ("1", "2", "3")
    ]
    store.transition(ids[2], (PENDING,), APPROVED)
    store.conn.execute("UPDATE drafts SET created_at = '2026-10-01T00:00:00+00:00' WHERE id = ?", (ids[0],))
    # Both sides of the cutoff are fixed: the second draft's real "now" would decide the result.
    store.conn.execute("UPDATE drafts SET created_at = '2026-12-01T00:00:00+00:00' WHERE id = ?", (ids[1],))
    assert [d.id for d in store.pending_before("2026-11-01")] == [ids[0]]
    assert [d.id for d in store.pending_before(None)] == ids[:2]
    assert store.reject_pending(ids, "stale backlog") == 2
    statuses = {d.id: (d.status, d.note) for d in store.list_drafts()}
    assert statuses[ids[0]] == ("rejected", "stale backlog")
    assert statuses[ids[2]] == (APPROVED, None)
    store.close()


def _approved_twitter(tmp_path):
    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("0.1.0"))
    poll(cfg, store, http, publishers())
    http.payloads = routes("0.1.0", "0.2.0")
    poll(cfg, store, http, publishers())
    draft = next(d for d in store.list_drafts() if d.platform == "twitter")
    approve(store, TwitterPublisher(), draft.id, None, gate=load_gate({}))
    return store, http, draft


def test_manual_x_hands_off_without_calling_the_api(tmp_path):
    store, http, draft = _approved_twitter(tmp_path)
    calls = len(http.calls)
    result = publish_draft(store, TwitterPublisher(), store.get(draft.id), {}, http, gate=load_gate({}))
    assert result.handed_off and len(http.calls) == calls
    assert store.get(draft.id).status == HANDED_OFF
    link = TwitterPublisher().handoff_url(store.get(draft.id))
    assert link.startswith("https://x.com/intent/post?text=argus-atlas%200.2.0")
    assert "%2F%2Fpypi.org" in link

    confirmed = confirm(store, draft.id, "https://twitter.com/dragonhound3/status/1234567890?s=20")
    assert confirmed.status == PUBLISHED
    assert confirmed.external_id == "https://x.com/dragonhound3/status/1234567890"
    store.close()


def test_confirm_rejects_bad_post_urls_and_url_can_be_added_later(tmp_path):
    store, http, draft = _approved_twitter(tmp_path)
    publish_draft(store, TwitterPublisher(), store.get(draft.id), {}, http, gate=load_gate({}))
    for bad in ("http://x.com/a/status/1", "https://evil.example/a/status/1", "https://x.com/a/likes"):
        with pytest.raises(ReviewError):
            confirm(store, draft.id, bad)
    assert store.get(draft.id).status == HANDED_OFF
    confirm(store, draft.id)
    assert store.get(draft.id).external_id is None
    later = confirm(store, draft.id, "https://x.com/dragonhound3/status/42")
    assert later.external_id == "https://x.com/dragonhound3/status/42"
    with pytest.raises(ReviewError):
        confirm(store, draft.id, "https://x.com/dragonhound3/status/43")
    store.close()


def test_twitter_mode_comes_from_the_destination(tmp_path):
    from argus_herald.config import Destination
    from argus_herald.platforms import configured_publishers

    assert TwitterPublisher().configure(Destination(mode="api")).manual is False
    assert TwitterPublisher().configure(None).manual is True
    assert TwitterPublisher("api").missing_secrets({}) and not TwitterPublisher().missing_secrets({})
    assert configured_publishers(config(tmp_path))["twitter"].manual is True
    path = tmp_path / "bad.yaml"
    path.write_text("pypi: {projects: [a]}\ndestinations:\n  twitter: {mode: auto}\n", encoding="utf-8")
    with pytest.raises(Exception, match="mode must be one of"):
        load_config(path)


def test_a_draft_being_published_cannot_be_rejected(tmp_path):
    from argus_herald.models import PUBLISHING

    store, _http, draft = _approved_twitter(tmp_path)
    assert store.transition(draft.id, (APPROVED,), PUBLISHING) is not None  # a publisher has claimed it
    with pytest.raises(ReviewError, match="being published"):
        reject(store, draft.id, "too late")
    assert store.get(draft.id).status == PUBLISHING
    # The publisher's result still lands.
    done = store.transition(draft.id, (PUBLISHING,), PUBLISHED, external_id="https://x.com/a/status/1")
    assert done is not None and done.external_id == "https://x.com/a/status/1"
    store.close()


def test_a_stale_publish_claim_and_a_handoff_can_still_be_rejected(tmp_path):
    from argus_herald.models import PUBLISHING
    from argus_herald.workflow import STALE_PUBLISH

    store, http, draft = _approved_twitter(tmp_path)
    store.transition(draft.id, (APPROVED,), PUBLISHING)
    died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
    store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, draft.id))
    store.conn.commit()
    assert reject(store, draft.id, "the run died").status == "rejected"
    other = next(d for d in store.list_drafts() if d.platform == "patreon")
    approve(store, PatreonPublisher(), other.id, None, gate=load_gate({}))
    publish_draft(store, PatreonPublisher(), store.get(other.id), {}, http, gate=load_gate({}))
    assert store.get(other.id).status == HANDED_OFF
    assert reject(store, other.id, "never posted").status == "rejected"
    store.close()


def test_github_only_config_with_no_destinations_reports_instead_of_crashing(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "github: {owner: smk762, repos: [argus-studio]}\ndestinations:\n  twitter: {enabled: false}\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    store = Store(tmp_path / "state.sqlite")
    events = poll(cfg, store, FakeHttp({}), [])
    assert (events[-1].kind, events[-1].project) == ("error", "github smk762")
    assert "No destinations are enabled" in events[-1].detail
    store.close()


def test_an_http_error_on_one_release_does_not_end_the_poll(tmp_path, monkeypatch):
    from argus_herald import workflow
    from argus_herald.http import HttpError

    cfg = config(tmp_path)
    store = Store(cfg.store_path)
    http = FakeHttp(routes("1"))
    poll(cfg, store, http, publishers())
    http.payloads = routes("1", "2", "3")
    real = workflow._draft_release

    def flaky(store, http, publishers, project, version):
        if version == "2":
            raise HttpError("GET", "https://pypi.org/pypi/argus-atlas/2/json", 503)
        return real(store, http, publishers, project, version)

    monkeypatch.setattr(workflow, "_draft_release", flaky)
    events = poll(cfg, store, http, publishers())
    assert [(e.kind, e.version) for e in events] == [("error", "2"), ("draft", "3")]
    assert "HTTP 503" in events[0].detail and not store.seen("argus-atlas", "2")
    store.close()


def test_a_draft_another_run_is_publishing_is_not_published_again(tmp_path):
    from argus_herald.models import PUBLISHING
    from argus_herald.workflow import STALE_PUBLISH

    store, http, draft = _approved_twitter(tmp_path)
    read_before = store.get(draft.id)  # a second run read it while it was still approved
    assert store.transition(draft.id, (APPROVED,), PUBLISHING) is not None  # the first run's claim
    with pytest.raises(ReviewError, match="changed before it could be published"):
        publish_draft(store, TwitterPublisher(), read_before, {}, http, gate=load_gate({}))
    with pytest.raises(ReviewError, match="already being published"):
        publish_draft(store, TwitterPublisher(), store.get(draft.id), {}, http, gate=load_gate({}))
    assert store.get(draft.id).status == PUBLISHING
    # A claim left by a run that died can still be published.
    died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
    store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, draft.id))
    publish_draft(store, TwitterPublisher(), store.get(draft.id), {}, http, gate=load_gate({}))
    assert store.get(draft.id).status == HANDED_OFF
    store.close()


def test_scheduled_publish_takes_over_a_stale_publishing_claim(tmp_path):
    """The watcher passes due_at. A claim a run left behind is still that scheduled row, so it can
    be taken over; claiming only from approved leaves it publishing."""
    from argus_herald.models import PUBLISHING
    from argus_herald.workflow import STALE_PUBLISH

    store, http, draft = _approved_twitter(tmp_path)
    when = datetime.now(UTC).replace(second=0, microsecond=0).isoformat()
    assert store.set_publish_at(draft.id, when)
    assert store.transition(draft.id, (APPROVED,), PUBLISHING) is not None
    died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
    store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, draft.id))
    result = publish_draft(store, TwitterPublisher(), store.get(draft.id), {}, http, gate=load_gate({}), due_at=when)
    assert result.handed_off and store.get(draft.id).status == HANDED_OFF
    store.close()


def test_a_stale_api_claim_can_be_published_for_its_slot_once_checked(tmp_path):
    """retry_unknown means a person looked. due_at must not refuse the stale claim that was checked."""
    from argus_herald.models import PUBLISHING, PublishResult
    from argus_herald.workflow import STALE_PUBLISH

    store, http, draft = _approved_twitter(tmp_path)
    when = datetime.now(UTC).replace(second=0, microsecond=0).isoformat()
    assert store.set_publish_at(draft.id, when)
    posts = []

    class Api(TwitterPublisher):
        def publish(self, locked, env, http):
            posts.append(locked.id)
            return PublishResult(external_id="https://x.com/dragonhound3/status/5", detail="posted")

    assert store.transition(draft.id, (APPROVED,), PUBLISHING) is not None
    died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
    store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, draft.id))
    publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}), due_at=when, retry_unknown=True)
    assert posts == [draft.id] and store.get(draft.id).status == PUBLISHED
    store.close()


def test_a_stale_claim_taken_over_after_it_was_read_cannot_be_rejected(tmp_path, monkeypatch):
    from argus_herald import workflow
    from argus_herald.models import PUBLISHING
    from argus_herald.workflow import STALE_PUBLISH

    store, _http, draft = _approved_twitter(tmp_path)
    store.transition(draft.id, (APPROVED,), PUBLISHING)
    died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
    store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, draft.id))
    stale = store.get(draft.id)
    assert store.transition(draft.id, (PUBLISHING,), PUBLISHING) is not None  # a new run claims it
    monkeypatch.setattr(workflow, "_require_draft", lambda _store, _id: stale)
    with pytest.raises(ReviewError):
        reject(store, draft.id, "the run died")
    assert store.get(draft.id).status == PUBLISHING
    store.close()


def test_two_confirms_racing_on_a_published_draft_keep_the_first_url(tmp_path, monkeypatch):
    from argus_herald import workflow

    store, http, draft = _approved_twitter(tmp_path)
    publish_draft(store, TwitterPublisher(), store.get(draft.id), {}, http, gate=load_gate({}))
    confirm(store, draft.id)  # posted, URL not known yet
    read_before = store.get(draft.id)
    confirm(store, draft.id, "https://x.com/dragonhound3/status/1")
    monkeypatch.setattr(workflow, "_require_draft", lambda _store, _id: read_before)
    with pytest.raises(ReviewError, match="already published"):
        confirm(store, draft.id, "https://x.com/dragonhound3/status/2")
    assert store.get(draft.id).external_id == "https://x.com/dragonhound3/status/1"
    store.close()


def test_a_post_that_went_out_while_the_draft_changed_is_still_recorded(tmp_path, monkeypatch):
    """The post is live, so the draft is marked published with its URL even though another run
    failed it meanwhile; left FAILED with no URL, it would be published again."""
    from argus_herald import workflow
    from argus_herald.models import FAILED, PUBLISHING, PublishResult

    store, http, draft = _approved_twitter(tmp_path)

    class Racing(TwitterPublisher):
        def publish(self, locked, env, http):
            store.transition(locked.id, (PUBLISHING,), FAILED, error="another run")
            return PublishResult(external_id="https://x.com/dragonhound3/status/9", detail="posted")

    queued = []
    monkeypatch.setattr(workflow, "_queue_mint_report", lambda _store, draft_id, at=None: queued.append(draft_id))
    publish_draft(store, Racing("api"), store.get(draft.id), {}, http, gate=load_gate({}))
    recorded = store.get(draft.id)
    assert (recorded.status, recorded.external_id) == (PUBLISHED, "https://x.com/dragonhound3/status/9")
    assert queued == [draft.id]
    with pytest.raises(ReviewError):
        publish_draft(store, Racing("api"), recorded, {}, http, gate=load_gate({}))
    store.close()


def _publish_while(store, http, draft, change):
    """Publish the draft; *change* runs while the post is being sent, after the run's claim went stale."""
    from argus_herald.models import PublishResult
    from argus_herald.workflow import STALE_PUBLISH

    class Slow(TwitterPublisher):
        def publish(self, locked, env, http):
            died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
            store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, locked.id))
            change()
            return PublishResult(external_id="https://x.com/dragonhound3/status/1", detail="posted")

    publish_draft(store, Slow("api"), store.get(draft.id), {}, http, gate=load_gate({}))


def test_a_late_result_leaves_a_newer_claim_alone_and_its_text_is_not_posted_again(tmp_path):
    from argus_herald.models import FAILED, PUBLISHING, PublishResult

    store, http, draft = _approved_twitter(tmp_path)
    posts = []

    class Api(TwitterPublisher):
        def publish(self, locked, env, http):
            posts.append(locked.id)
            return PublishResult(external_id="https://x.com/dragonhound3/status/2", detail="posted")

    def take_over():
        assert store.transition(draft.id, (PUBLISHING,), PUBLISHING) is not None
        # A takeover comes minutes after the first claim, so its stamp differs (stamps are whole seconds).
        later = (datetime.now(UTC) + timedelta(minutes=11)).isoformat()
        store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (later, draft.id))

    _publish_while(store, http, draft, take_over)
    claimed = store.get(draft.id)
    assert (claimed.status, claimed.external_id) == (PUBLISHING, None)
    # X refuses the newer run, which on its own would make a plain retry safe.
    store.transition(draft.id, (PUBLISHING,), FAILED, error="HTTP 401")
    with pytest.raises(ReviewError, match="already went out .*status/1"):
        publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}))
    assert posts == []
    # A person looked and it isn't there.
    publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}), retry_unknown=True)
    assert posts == [draft.id] and store.get(draft.id).status == PUBLISHED
    store.close()


def test_a_late_result_does_not_mark_a_reapproved_new_text_published(tmp_path):
    from argus_herald.models import FAILED, PUBLISHING, PublishResult
    from argus_herald.workflow import edit_draft

    store, http, draft = _approved_twitter(tmp_path)
    gate = load_gate({})
    posts = []

    class Api(TwitterPublisher):
        def publish(self, locked, env, http):
            posts.append(locked.body)
            return PublishResult(external_id="https://x.com/dragonhound3/status/2", detail="posted")

    def fail_edit_approve():
        store.transition(draft.id, (PUBLISHING,), FAILED, error="another run")
        edit_draft(store, TwitterPublisher(), draft.id, draft.title, "new text")
        approve(store, TwitterPublisher(), draft.id, None, gate=gate)

    _publish_while(store, http, draft, fail_edit_approve)
    current = store.get(draft.id)
    assert (current.status, current.external_id, current.body) == (APPROVED, None, "new text")
    publish_draft(store, Api("api"), current, {}, http, gate=gate)
    assert posts == ["new text"]
    assert store.get(draft.id).external_id == "https://x.com/dragonhound3/status/2"
    store.close()


def test_a_late_result_leaves_a_rejected_draft_rejected(tmp_path):
    store, http, draft = _approved_twitter(tmp_path)
    _publish_while(store, http, draft, lambda: reject(store, draft.id, "the run died"))
    rejected = store.get(draft.id)
    assert (rejected.status, rejected.note, rejected.external_id) == ("rejected", "the run died", None)
    assert store.unrecorded_post(rejected)["external_id"] == "https://x.com/dragonhound3/status/1"
    store.close()


def test_a_late_result_whose_draft_is_gone_fails_clearly(tmp_path):
    store, http, draft = _approved_twitter(tmp_path)
    with pytest.raises(ReviewError, match="status/1.*could not be marked"):
        _publish_while(store, http, draft, lambda: store.conn.execute("DELETE FROM drafts WHERE id = ?", (draft.id,)))
    store.close()


def test_a_late_result_keeps_the_error_of_another_attempt(tmp_path):
    from argus_herald.models import FAILED, PUBLISHING

    store, http, draft = _approved_twitter(tmp_path)
    error = "HTTP 503 (the post may have gone out anyway)"
    _publish_while(store, http, draft, lambda: store.transition(draft.id, (PUBLISHING,), FAILED, error=error))
    recorded = store.get(draft.id)
    assert (recorded.status, recorded.error) == (PUBLISHED, error)
    assert recorded.external_id == "https://x.com/dragonhound3/status/1"
    store.close()


def test_a_result_is_not_written_over_another_runs_result(tmp_path):
    from argus_herald.models import PUBLISHING, PublishResult

    store, http, draft = _approved_twitter(tmp_path)

    class Racing(TwitterPublisher):
        def publish(self, locked, env, http):
            store.transition(locked.id, (PUBLISHING,), PUBLISHED, external_id="https://x.com/dragonhound3/status/1")
            return PublishResult(external_id="https://x.com/dragonhound3/status/2", detail="posted")

    publish_draft(store, Racing("api"), store.get(draft.id), {}, http, gate=load_gate({}))
    assert store.get(draft.id).external_id == "https://x.com/dragonhound3/status/1"
    store.close()


def test_a_claim_left_by_a_run_that_died_is_not_posted_again_unasked(tmp_path):
    """The run may have died after the post went out: a person checks first and says so."""
    from argus_herald.models import PUBLISHING, PublishResult
    from argus_herald.workflow import STALE_PUBLISH

    store, http, draft = _approved_twitter(tmp_path)
    posts = []

    class Api(TwitterPublisher):
        def publish(self, locked, env, http):
            posts.append(locked.id)
            return PublishResult(external_id="https://x.com/dragonhound3/status/3", detail="posted")

    store.transition(draft.id, (APPROVED,), PUBLISHING)
    died = (datetime.now(UTC) - STALE_PUBLISH - timedelta(minutes=1)).isoformat()
    store.conn.execute("UPDATE drafts SET updated_at = ? WHERE id = ?", (died, draft.id))
    with pytest.raises(ReviewError, match="may have gone out"):
        publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}))
    assert posts == [] and store.get(draft.id).status == PUBLISHING
    publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}), retry_unknown=True)
    assert posts == [draft.id] and store.get(draft.id).status == PUBLISHED
    store.close()


@pytest.mark.parametrize(("status", "may_be_out"), [(0, True), (503, True), (401, False)])
def test_a_failed_publish_that_may_be_out_is_not_retried_unasked(tmp_path, status, may_be_out):
    from argus_herald.http import HttpError
    from argus_herald.models import FAILED, PublishResult

    store, http, draft = _approved_twitter(tmp_path)
    outcomes = [HttpError("POST", "https://api.x.com/2/tweets", status)]

    class Api(TwitterPublisher):
        def publish(self, locked, env, http):
            if outcomes:
                raise outcomes.pop()
            return PublishResult(external_id="https://x.com/dragonhound3/status/4", detail="posted")

    with pytest.raises(HttpError):
        publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}))
    assert store.get(draft.id).status == FAILED
    if may_be_out:
        with pytest.raises(ReviewError, match="may have gone out"):
            publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}))
        assert store.get(draft.id).status == FAILED
    publish_draft(store, Api("api"), store.get(draft.id), {}, http, gate=load_gate({}), retry_unknown=may_be_out)
    assert store.get(draft.id).status == PUBLISHED
    store.close()


@pytest.mark.parametrize(
    ("status", "may_be_out"),
    [(0, True), (503, True), (401, False), (429, False)],
)
def test_a_failed_publish_says_when_the_post_may_be_out_anyway(tmp_path, status, may_be_out):
    from argus_herald.http import HttpError
    from argus_herald.models import FAILED

    store, http, draft = _approved_twitter(tmp_path)

    class Failing(TwitterPublisher):
        def publish(self, locked, env, http):
            raise HttpError("POST", "https://api.x.com/2/tweets", status)

    with pytest.raises(HttpError):
        publish_draft(store, Failing("api"), store.get(draft.id), {}, http, gate=load_gate({}))
    failed = store.get(draft.id)
    assert failed.status == FAILED
    assert ("may have gone out" in failed.error) is may_be_out
    assert "HTTP" in failed.error
    store.close()


def test_a_stale_approved_snapshot_does_not_claim_a_draft_that_failed_meanwhile(tmp_path):
    """publish_due loads all due drafts up front; if another run times out on one before this run
    reaches it, the old APPROVED snapshot must not bypass outcome_unknown and post it again."""
    from argus_herald.http import HttpError
    from argus_herald.models import FAILED, PublishResult
    from argus_herald.schedule import iso, publish_due

    store = Store(tmp_path / "state.sqlite")
    now = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
    due = iso(now - timedelta(minutes=5))
    first_id, _ = store.add_draft(project="p", version="1", platform="discord", title="", body="first", link="l")
    second_id, _ = store.add_draft(project="p", version="1", platform="twitter", title="", body="second", link="l")
    for did in (first_id, second_id):
        store.transition(did, (PENDING,), APPROVED)
        store.set_publish_at(did, due)
    gate = load_gate({})
    attempts = []

    class FlakyX(TwitterPublisher):
        def publish(self, locked, env, http):
            attempts.append(locked.id)
            if len(attempts) == 1:
                raise HttpError("POST", "https://api.x.com/2/tweets", 0)  # timed out: post may be out
            return PublishResult(external_id="https://x.com/dragonhound3/status/99", detail="posted")

    x_pub = FlakyX("api")

    class OverlappingFirst(DiscordPublisher):
        def publish(self, locked, env, http):
            # Another process tries to publish second_id and times out while publish_due holds its snapshot.
            with pytest.raises(HttpError):
                publish_draft(store, x_pub, store.get(second_id), {}, http, gate=gate)
            return PublishResult(external_id="https://discord.example/1", detail="posted")

    pubs = {"discord": OverlappingFirst(), "twitter": x_pub}
    results = publish_due(store, pubs, {}, {}, None, gate, now)
    assert attempts == [second_id]  # not sent a second time without retry_unknown
    assert [(r.draft.id, r.kind) for r in results] == [(first_id, "published"), (second_id, "failed")]
    after = store.get(second_id)
    assert after.status == FAILED and "may have gone out" in (after.error or "")
    store.close()


def test_the_mint_report_bookkeeping_never_fails_the_publish_it_follows(tmp_path, monkeypatch):
    import sqlite3

    from argus_herald.workflow import _queue_mint_report

    store = Store(tmp_path / "state.sqlite")

    def busy(_draft_id):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(store, "get", busy)
    _queue_mint_report(store, 1)  # logged, not raised
    store.close()


def test_a_destination_that_cannot_render_the_post_leaves_no_drafts(tmp_path):
    from argus_herald.models import Post
    from argus_herald.workflow import compose

    class Broken(PatreonPublisher):
        def render_post(self, post):
            raise ValueError("too long for this destination")

    store = Store(tmp_path / "state.sqlite")
    post = Post(kind="note", subject="A note", text="Some text", link="https://example.com/a")
    with pytest.raises(ValueError, match="too long"):
        compose(store, [TwitterPublisher(), Broken()], post)
    assert store.list_drafts() == []
    store.close()


def test_rebaseline_of_some_projects_does_not_record_a_full_baseline(tmp_path):
    cfg = config(tmp_path)
    cfg.projects = ["argus-atlas", "argus-lens"]
    store = Store(cfg.store_path)
    events = rebaseline(cfg, store, FakeHttp(routes("0.1.0")), ["argus-atlas"])
    assert [event.kind for event in events] == ["baseline"]
    assert store.get_meta(BASELINE_KEY) is None
    assert not store.is_baselined("argus-lens")
    store.close()


def test_a_digest_that_fails_to_build_is_retried_on_the_next_poll(tmp_path, monkeypatch):
    from argus_herald import digest, workflow
    from argus_herald.workflow import close_digests

    site = tmp_path / "site"
    site.mkdir()
    path = tmp_path / "c.yaml"
    path.write_text(
        "pypi: {projects: [argus-atlas]}\n"
        "destinations:\n  twitter: {enabled: true}\n"
        f"digest:\n  anchor: 2026-11-16\n  window_days: 14\n  site_url: https://example.org/updates\n  site_dir: {site}\n",
        encoding="utf-8",
    )
    cfg = load_config(path)
    store = Store(tmp_path / "s.sqlite")
    store.add_release(
        project="argus-atlas",
        version="0.2.0",
        released_at="2026-11-18T10:00:00+00:00",
        summary="Bake tiles",
        notes="",
        url="https://pypi.org/project/argus-atlas/0.2.0/",
    )
    now = datetime(2026, 11, 30, 1, tzinfo=UTC)
    real = digest.build_digest

    def down(*args, **kwargs):
        raise OSError("drafting backend unreachable")

    monkeypatch.setattr(digest, "build_digest", down)
    events = close_digests(cfg, store, [TwitterPublisher()], now=now)
    assert [(e.kind, e.detail) for e in events] == [("error", "drafting backend unreachable")]
    assert store.digests() == []
    assert len(store.releases(open_only=True)) == 1

    monkeypatch.setattr(digest, "build_digest", real)
    real_gate = workflow.load_gate

    def unreadable(_privacy):
        raise OSError("deny-list unreadable")

    monkeypatch.setattr(workflow, "load_gate", unreadable)  # not GateUnavailable: still dropped, still retried
    events = close_digests(cfg, store, [TwitterPublisher()], now=now)
    assert [(e.kind, e.detail) for e in events] == [("error", "deny-list unreadable")]
    assert store.digests() == []

    monkeypatch.setattr(workflow, "load_gate", real_gate)
    events = close_digests(cfg, store, [TwitterPublisher()], now=now)
    assert [e.kind for e in events] == ["digest"]
    assert [d.kind for d in store.list_drafts()] == ["digest"]
    store.close()


def _png(tmp_path):
    from PIL import Image

    path = tmp_path / "shot.png"
    Image.new("RGB", (8, 8), (0, 90, 0)).save(path)
    return path


def _approved_draft(store, *, platform="twitter", version="0.1.0"):
    draft_id, created = store.add_draft(
        project="argus-atlas", version=version, platform=platform, title="", body="b", link="l"
    )
    assert created
    assert store.transition(draft_id, (PENDING,), APPROVED) is not None
    assert store.set_publish_at(draft_id, "2099-01-01T00:00:00+00:00")
    return draft_id


def test_a_publisher_cannot_read_unreviewed_media_on_an_approved_draft(tmp_path):
    """Attaching media must not commit the new row while the draft is still approved.

    A publisher polls approved drafts on its own connection. Without one transaction around
    the insert and the approval drop, that connection sees the new file on a draft it may publish.
    """
    import sqlite3

    class PublishingReader(Store):
        def add_media(self, draft_id, **kwargs):
            media_id = super().add_media(draft_id, **kwargs)
            other = sqlite3.connect(self.path, timeout=5, isolation_level=None)
            try:
                row = other.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()
                visible = other.execute("SELECT 1 FROM draft_media WHERE id = ?", (media_id,)).fetchone()
            finally:
                other.close()
            assert not (visible is not None and row[0] == APPROVED)
            return media_id

    store = PublishingReader(tmp_path / "herald.sqlite")
    approved = _approved_draft(store)
    pending, _ = store.add_draft(
        project="argus-atlas", version="0.1.0", platform="patreon", title="", body="b", link="l"
    )
    ids = attach_media(store, tmp_path / "media", approved, _png(tmp_path), "A green square", all_drafts=True)
    assert len(ids) == 2
    assert store.get(approved).status == PENDING
    assert store.get(approved).publish_at is None  # back to review: its slot is released with the approval
    assert store.get(pending).status == PENDING
    assert [item["alt"] for item in store.media(approved)] == ["A green square"]
    assert [item["alt"] for item in store.media(pending)] == ["A green square"]
    # A failed draft may be published again, but attaching does not approve it.
    failed, _ = store.add_draft(
        project="argus-atlas", version="0.2.0", platform="twitter", title="", body="b", link="l"
    )
    assert store.transition(failed, (PENDING,), "failed") is not None
    attach_media(store, tmp_path / "media", failed, _png(tmp_path), "Still failing")
    assert store.get(failed).status == "failed"
    assert len(store.media(failed)) == 1
    store.close()


def test_a_crash_while_attaching_does_not_leave_unreviewed_media_approved(tmp_path):
    """If the process dies after the media row is written, the draft must not stay approved with it."""

    class DyingStore(Store):
        def add_media(self, draft_id, **kwargs):
            super().add_media(draft_id, **kwargs)
            raise RuntimeError("process died after the media row was written")

    store = DyingStore(tmp_path / "herald.sqlite")
    draft_id = _approved_draft(store)
    with pytest.raises(RuntimeError, match="process died after the media row"):
        attach_media(store, tmp_path / "media", draft_id, _png(tmp_path), "A green square")
    draft = store.get(draft_id)
    assert draft.status == APPROVED
    assert draft.publish_at == "2099-01-01T00:00:00+00:00"
    assert store.media(draft_id) == []
    store.close()


def test_approve_refuses_when_draft_is_edited_before_transition(tmp_path, gate):
    store = Store(tmp_path / "state.sqlite")
    draft_id, _ = store.add_draft(
        project="argus-atlas",
        version="0.2.0",
        platform="twitter",
        title="",
        body="Safe text",
        link="https://pypi.org/project/argus-atlas/0.2.0/",
    )
    real_transition = store.transition

    def edit_before_transition(*args, **kwargs):
        store.transition = real_transition
        store.update_text(draft_id, "", "Edited unseen text", (PENDING,))
        return real_transition(*args, **kwargs)

    store.transition = edit_before_transition
    with pytest.raises(ReviewError, match="changed while being approved"):
        approve(store, TwitterPublisher(), draft_id, None, gate=gate)
    current = store.get(draft_id)
    assert current.status == PENDING
    assert current.body == "Edited unseen text"
    store.close()


def test_close_digests_recovers_digest_row_left_by_interrupted_build(tmp_path):
    from datetime import date

    from argus_herald.config import Config, DigestSettings
    from argus_herald.workflow import close_digests

    cfg = Config(
        users=[],
        projects=[],
        ignore=[],
        destinations={},
        store_path=tmp_path / "state.sqlite",
        digest=DigestSettings(anchor=date(2026, 11, 16), window_days=7),
    )
    store = Store(cfg.store_path)
    store.add_release(
        project="argus-atlas",
        version="0.2.0",
        released_at="2026-11-18T12:00:00+00:00",
        summary="Atlas",
        notes="Fixes",
        url="https://pypi.org/project/argus-atlas/0.2.0/",
    )
    # Simulate a process killed right after create_digest committed, before build_digest finished.
    store.create_digest("2026-11-16", "2026-11-22", "2026-11-23T00:00:00+00:00")
    assert store.list_drafts(post_key="digest:2026-11-16") == []

    events = close_digests(cfg, store, [TwitterPublisher()], now=datetime(2026, 11, 24, tzinfo=UTC))
    assert len(events) == 1 and events[0].kind == "digest" and events[0].draft_ids
    assert len(store.list_drafts(post_key="digest:2026-11-16")) == 1
    assert store.digest(1)["error"] is None
    store.close()


def test_close_digests_store_failure_records_error_and_continues_remaining_windows(tmp_path):
    from datetime import date

    from argus_herald.config import Config, DigestSettings
    from argus_herald.workflow import close_digests

    cfg = Config(
        users=[],
        projects=[],
        ignore=[],
        destinations={},
        store_path=tmp_path / "state.sqlite",
        digest=DigestSettings(anchor=date(2026, 11, 16), window_days=7),
    )
    store = Store(cfg.store_path)
    store.add_release(
        project="argus-atlas",
        version="0.2.0",
        released_at="2026-11-18T12:00:00+00:00",
        summary="Atlas",
        notes="Fixes",
        url="https://pypi.org/project/argus-atlas/0.2.0/",
    )
    store.add_release(
        project="argus-atlas",
        version="0.3.0",
        released_at="2026-11-25T12:00:00+00:00",
        summary="Atlas 2",
        notes="More fixes",
        url="https://pypi.org/project/argus-atlas/0.3.0/",
    )
    real_update = store.update_digest
    failed_once = False

    def flaky_update(digest_id, **fields):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise RuntimeError("transient db error")
        return real_update(digest_id, **fields)

    store.update_digest = flaky_update
    events = close_digests(cfg, store, [TwitterPublisher()], now=datetime(2026, 12, 1, tzinfo=UTC))
    assert [e.kind for e in events] == ["error", "digest"]
    assert "transient db error" in events[0].detail
    # The failed window's empty digest row was dropped so a future poll retries it.
    assert [d["period_from"] for d in store.digests()] == ["2026-11-23"]
    assert len(store.list_drafts(post_key="digest:2026-11-23")) == 1
    store.close()


def test_publish_draft_with_due_at_rejects_failed_draft_clearly(tmp_path):
    from argus_herald.models import FAILED

    store = Store(tmp_path / "state.sqlite")
    draft_id, _ = store.add_draft(
        project="argus-atlas",
        version="0.2.0",
        platform="twitter",
        title="",
        body="argus-atlas 0.2.0 is out",
        link="https://pypi.org/project/argus-atlas/0.2.0/",
    )
    due = "2026-11-20T12:00:00+00:00"
    store.transition(draft_id, (PENDING,), APPROVED, publish_at=due)
    store.transition(draft_id, (APPROVED,), FAILED, error="HTTP 400 refused")
    draft = store.get(draft_id)
    with pytest.raises(ReviewError, match="cannot be published on a schedule"):
        publish_draft(store, TwitterPublisher(), draft, {}, None, gate=load_gate({}), due_at=due)
    assert store.get(draft_id).status == FAILED
    store.close()


def test_publish_draft_records_handoff_when_claim_was_lost_and_fails_if_unrecordable(tmp_path):
    from argus_herald.models import PUBLISHING, REJECTED, PublishResult

    store = Store(tmp_path / "state.sqlite")
    draft_id, _ = store.add_draft(
        project="argus-atlas",
        version="0.2.0",
        platform="twitter",
        title="",
        body="argus-atlas 0.2.0 is out",
        link="https://pypi.org/project/argus-atlas/0.2.0/",
    )
    store.transition(draft_id, (PENDING,), APPROVED)

    class HandoffThatLosesClaim(TwitterPublisher):
        def publish(self, draft, env, http):
            # Another actor rejected the draft while the handoff was running.
            store.transition(draft.id, (PUBLISHING,), REJECTED, note="stale")
            return PublishResult(external_id=None, detail="opened intent", handed_off=True)

    result = publish_draft(store, HandoffThatLosesClaim(), store.get(draft_id), {}, None, gate=load_gate({}))
    assert result.handed_off is True
    updated = store.get(draft_id)
    assert updated.status == HANDED_OFF
    assert updated.note == "opened intent"

    # When even the recovery transition cannot persist (row gone), publish_draft must raise.
    draft2_id, _ = store.add_draft(
        project="argus-atlas",
        version="0.3.0",
        platform="twitter",
        title="",
        body="argus-atlas 0.3.0 is out",
        link="https://pypi.org/project/argus-atlas/0.3.0/",
    )
    store.transition(draft2_id, (PENDING,), APPROVED)

    class HandoffWhoseRowDisappears(TwitterPublisher):
        def publish(self, draft, env, http):
            store.conn.execute("DELETE FROM drafts WHERE id = ?", (draft.id,))
            return PublishResult(external_id=None, detail="opened intent", handed_off=True)

    with pytest.raises(ReviewError, match="could not be marked"):
        publish_draft(store, HandoffWhoseRowDisappears(), store.get(draft2_id), {}, None, gate=load_gate({}))
    store.close()
