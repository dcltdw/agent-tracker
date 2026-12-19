"""The snapshot behind the README screenshots: a made-up web shop, the Carrots and Kale Store.

Every name, title, ticket and line here is invented; nothing real appears (the PR links keep the fixture's reserved
example.test form). The snapshot is a whole `GET /api/state` body in the shape the stand-in tracker answers, built with
the helpers of dashboard_fixture so every visible value is chosen directly.
"""
from .dashboard_fixture import NOW, bentry, briefing_view, card, prow, snapshot, srow, standup_view

STORE = "carrotsandkale/storefront"
CHECKOUT = "carrotsandkale/checkout"
INVENTORY = "carrotsandkale/inventory"


def _session(key, section, directory, **kw):
    kw.setdefault("dir", "/work/" + directory)
    if not key.startswith("oc-"):
        kw.setdefault("resume", "cd %s && claude --resume %s" % (kw["dir"], key[3:]))
    return srow(key, section, **kw)


def readme_snapshot():
    sessions = [
        _session("cc-picker", "high", "storefront", title="Add the bunch-size picker to product pages", tab_no=1,
                 summary="Picker works for carrots, kale and beets; tests pass.",
                 needs="Open the PR against storefront now?",
                 prompt="Add a bunch-size picker (single, bunch, crate) to product pages.",
                 business_wait_seconds=3120.0, wall_wait_seconds=4500.0),
        _session("cc-charge", "high", "checkout", state="running", title="Fix the double charge on reordered subscriptions",
                 tab_no=2, updated=NOW - 300),
        _session("cc-slots", "medium", "checkout", kind="permission", title="Migrate the delivery-slot calendar",
                 tab_no=3, needs="Allow edit of checkout/slots.py?", business_wait_seconds=2400.0,
                 wall_wait_seconds=2400.0),
        _session("oc-ses_kale42", "medium", "storefront", title="Write the kale storage care guide",
                 needs="Should the guide cover freezing too?", resume="opencode --session ses_kale42",
                 business_wait_seconds=600.0, wall_wait_seconds=600.0),
        _session("cc-sku", "medium", "inventory", state="running", title="Rename SKU fields in the inventory export",
                 tab_no=4),
        _session("cc-seeds", "medium", "inventory", state="running", kind="background",
                 title="Re-import the spring seed catalogue", tab_no=5),
        _session("cc-footer", "low", "storefront", title="Tidy the farm partner list in the footer",
                 needs="Alphabetical, or grouped by region?"),
        _session("cc-smoothie", "cleanup", "storefront", state="ended", title="Spike: kale smoothie recommender",
                 orphan_reason="no reply after 4 business hours"),
        _session("cc-banner", "parked", "storefront", title="Seasonal carrot banner", tab_no=7,
                 summary="On hold until the spring range is announced."),
    ]
    prs = [
        prow(211, "approved", STORE, title="Add organic badges to product cards"),
        prow(214, "approved", CHECKOUT, title="Bump the payments SDK", ci="pending", ci_wait=True),
        prow(208, "changes", STORE, title="Rework the produce search filters", ci="pending"),
        prow(57, "ci_failed", INVENTORY, title="Track harvest dates per batch"),
        prow(219, "awaiting", STORE, title="Show delivery windows in the cart", alerting=True, new_comments=3),
        prow(61, "awaiting", INVENTORY, title="Low-stock alerts for leafy greens"),
        prow(222, "draft", STORE, title="Draft: recipe ideas on kale pages"),
    ]
    banner = [bentry("comments", 219, STORE, title="Show delivery windows in the cart", count=3, since=NOW - 2700,
                     business_seconds=2700.0)]
    cards = [
        card(repo=STORE, name="storefront", ref="v3.4.0",
             tickets=[{"key": "CK-138", "title": "Organic badges", "note": "Badges show on every certified product.",
                       "reverted": False},
                      {"key": "CK-133", "title": "Bulk-buy discount", "note": "Pulled after a pricing mix-up.",
                       "reverted": True}],
             maintenance=2, copy="storefront: not yet in prod (prod at v3.4.0)\nCK-138  Organic badges"),
        card(repo=CHECKOUT, name="checkout", ref="v1.9.2",
             tickets=[{"key": "CK-147", "title": "Gift notes at checkout",
                       "note": "Shoppers can add a note to gift boxes.", "reverted": False}],
             maintenance=0, copy="checkout: not yet in prod (prod at v1.9.2)\nCK-147  Gift notes at checkout"),
    ]
    briefing = briefing_view(lines=[
        "- **Storefront:** Open the bunch-size picker PR (you); the search filters PR needs your changes.",
        "- **Checkout:** The double-charge fix is in progress; the payments SDK bump is waiting on CI.",
        "- **Inventory:** Harvest-date tracking fails CI on a time zone test.",
    ])
    standup = standup_view(lines=[
        "- **CK-142: Product pages:** Bunch-size picker built and tested.",
        "- **CK-151: Checkout:** Found the cause of the double charge on reordered subscriptions.",
        "Waiting on others: a review of the delivery windows PR.",
    ])
    return snapshot(sessions, prs, banner, cards, briefing, standup)
