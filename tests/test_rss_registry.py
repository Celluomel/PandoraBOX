import json

from cognition.research_mcp.rss_registry import RSSFeedRegistry


def test_existing_registry_migration_adds_france_feed_without_resetting_user_state(tmp_path):
    path = tmp_path / "rss_feeds.json"
    original = {
        "feeds": [
            {
                "feed_id": "custom-source",
                "url": "https://example.test/custom.xml",
                "name": "Custom source",
                "tags": ["news", "local"],
                "active": False,
                "success_count": 4,
                "fail_count": 1,
                "last_used": 123.0,
                "added_at": 100.0,
            },
        ],
    }
    path.write_text(json.dumps(original), encoding="utf-8")

    registry = RSSFeedRegistry(str(path))

    custom = next(feed for feed in registry.list_all() if feed.feed_id == "custom-source")
    france = next(feed for feed in registry.list_all() if feed.feed_id == "france24-france")
    assert custom.active is False
    assert custom.tags == ["news", "local"]
    assert custom.success_count == 4
    assert custom.fail_count == 1
    assert custom.last_used == 123.0
    assert france.active is True
    assert france.tags == ["news", "france"]
    assert france.url == "https://www.france24.com/fr/france/rss"

    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert "2027-01-france24-france" in persisted["applied_migrations"]
    assert len([feed for feed in persisted["feeds"] if feed["feed_id"] == "france24-france"]) == 1


def test_removed_migrated_france_feed_is_not_recreated_on_next_load(tmp_path):
    path = tmp_path / "rss_feeds.json"
    registry = RSSFeedRegistry(str(path))

    assert registry.remove_feed("france24-france") is True
    reloaded = RSSFeedRegistry(str(path))

    assert all(feed.feed_id != "france24-france" for feed in reloaded.list_all())


def test_fresh_registry_seeds_france_feed_once(tmp_path):
    path = tmp_path / "rss_feeds.json"

    registry = RSSFeedRegistry(str(path))
    reloaded = RSSFeedRegistry(str(path))

    assert sum(feed.feed_id == "france24-france" for feed in registry.list_all()) == 1
    assert sum(feed.feed_id == "france24-france" for feed in reloaded.list_all()) == 1
