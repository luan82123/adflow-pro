"""R33-01: /stopall phải thắng ENABLE tới muộn.

Ca (a) móc campaign_status_update(ENABLE): halt được bật trong chính lệnh ENABLE.
Ca (b) halt đã bật, claim pending còn sống: restore không được bật lại.
"""

from app import _stop_all


class FakeAPI:
    def __init__(self, lag_get=False):
        self.lag_get = lag_get
        self.calls = []
        self.state = {}
        self.get_view = {}
        self.on_status_update = None
        self.on_get = None
        self._in_hook = False

    def seed(self, kind, oid, status, **extra):
        record = {"status": status, **extra}
        self.state[(kind, str(oid))] = dict(record)
        self.get_view[(kind, str(oid))] = dict(record)

    def catch_up(self):
        self.get_view = {key: dict(value) for key, value in self.state.items()}

    def delivery_on(self, campaign_id="C-RACE"):
        return self.state.get(("campaign", campaign_id), {}).get("status") == "ENABLE"

    def _apply(self, kind, ids, status):
        status = str(status).upper()
        self.calls.append((kind, list(ids), status))
        for oid in ids:
            record = dict(self.state.get((kind, str(oid)), {}))
            record["status"] = status
            self.state[(kind, str(oid))] = record
            if not self.lag_get:
                self.get_view[(kind, str(oid))] = dict(record)

    def _update(self, kind, ids, status):
        if self.on_status_update and not self._in_hook:
            self._in_hook = True
            try:
                self.on_status_update(kind, ids, status)
            finally:
                self._in_hook = False
        self._apply(kind, ids, status)

    def campaign_status_update(self, adv, ids, status):
        self._update("campaign", ids, status)

    def adgroup_status_update(self, adv, ids, status):
        self._update("adgroup", ids, status)

    def ad_status_update(self, adv, ids, status):
        self._update("ad", ids, status)

    def smart_plus_campaign_status_update(self, adv, ids, status):
        self._update("campaign", ids, status)

    def smart_plus_adgroup_status_update(self, adv, ids, status):
        self._update("adgroup", ids, status)

    def smart_plus_ad_status_update(self, adv, ids, status):
        self._update("ad", ids, status)

    def _list(self, kind, id_field):
        if self.on_get and not self._in_hook:
            self._in_hook = True
            try:
                self.on_get(kind)
            finally:
                self._in_hook = False
        rows = []
        for (key, oid), record in self.get_view.items():
            if key != kind:
                continue
            row = {id_field: oid, "operation_status": record.get("status"), "modify_time": "2026-01-01 00:00:00"}
            row.update({name: value for name, value in record.items() if name != "status"})
            rows.append(row)
        return {"list": rows}

    def campaign_get(self, adv):
        return self._list("campaign", "campaign_id")

    def adgroup_get(self, adv):
        return self._list("adgroup", "adgroup_id")

    def ad_get(self, adv):
        return self._list("ad", "ad_id")


def _bodies():
    return {
        "mode": "",
        "campaign": {"operation_status": "ENABLE", "campaign_name": "QA Race CAM"},
        "adgroup": {"operation_status": "ENABLE", "adgroup_name": "QA Race ADG"},
        "ad": {"operation_status": "ENABLE", "ad_name": "QA Race AD"},
    }


def _setup(app, lag_get=False, with_claim=True, initial="DISABLE", arm=True, halt=False):
    store = app.extensions["adflow"]["store"]
    jobs = app.extensions["adflow"]["jobs"]
    fake = FakeAPI(lag_get=lag_get)
    fake.seed("campaign", "C-RACE", initial, campaign_name="QA Race CAM")
    fake.seed("adgroup", "G-RACE", initial, adgroup_name="QA Race ADG", campaign_id="C-RACE")
    fake.seed("ad", "A-RACE", initial, ad_name="QA Race AD", adgroup_id="G-RACE")
    jobs.runner.api_factory = lambda: fake
    store.replace_accounts([{"advertiser_id": "111", "bc_id": "", "name": "A", "status": "STATUS_ENABLE", "currency": "VND", "balance": 0}])
    jid = store.create_job("r33-race", {"name": "r33"}, [{"advertiser_id": "111"}], dry_run=False)
    created = {"campaign_id": "C-RACE", "adgroup_id": "G-RACE", "ad_ids": ["A-RACE"]}
    if with_claim:
        store.acquire_launch_claim("v-race", "111", jid)
        store.note_launch_ids("v-race", "111", created, owner_job_id=jid)
    store.schedule_late_reconcile("v-race", "111", jid, 0, "manual", _bodies(), created, arm, 60)
    store.set_setting("launch_halt", "1" if halt else "0")
    return store, jobs, fake, jid


def _off(fake):
    return fake.state[("campaign", "C-RACE")]["status"] == "DISABLE" and not fake.delivery_on()


def test_confirm_after_stopall_stays_off(app):
    store, jobs, fake, jid = _setup(app)
    jobs.reconcile_late()
    assert fake.delivery_on()
    _stop_all(lambda: fake, store)
    assert store.get_setting("launch_halt") == "1"
    assert _off(fake)
    store.mark_late_due("v-race", "111")
    jobs.reconcile_late()
    assert _off(fake)


def test_a_enable_hook_does_not_leave_the_campaign_on(app):
    for lag in (False, True):
        store, jobs, fake, jid = _setup(app, lag_get=lag)

        def hook(kind, ids, status, store=store, fake=fake):
            if status == "ENABLE" and kind == "campaign" and store.get_setting("launch_halt") != "1":
                _stop_all(lambda: fake, store)

        fake.on_status_update = hook
        jobs.reconcile_late()
        assert store.get_setting("launch_halt") == "1"
        assert _off(fake)
        fake.on_status_update = None
        store.mark_late_due("v-race", "111")
        jobs.reconcile_late()
        assert _off(fake)
        if lag:
            fake.catch_up()
            store.mark_late_due("v-race", "111")
            jobs.reconcile_late()
            assert _off(fake)
        store.mark_late_due("v-race", "111")
        jobs.reconcile_late()
        assert _off(fake)


def test_a_without_a_claim_stays_off_on_the_due_sweep(app):
    store, jobs, fake, jid = _setup(app, with_claim=False)

    def hook(kind, ids, status):
        if status == "ENABLE" and kind == "campaign" and store.get_setting("launch_halt") != "1":
            _stop_all(lambda: fake, store)

    fake.on_status_update = hook
    jobs.reconcile_late()
    assert store.get_setting("launch_halt") == "1"
    assert _off(fake)
    fake.on_status_update = None
    store.mark_late_due("v-race", "111")
    before = len(fake.calls)
    jobs.reconcile_late()
    assert _off(fake)
    assert not any(call[2] == "ENABLE" for call in fake.calls[before:])


def test_b_halt_with_a_live_pending_claim_does_not_restore(app):
    store, jobs, fake, jid = _setup(app, initial="ENABLE", halt=True)
    claim = store.get_launch_claim("v-race", "111") or {}
    assert claim.get("status") == "pending"
    assert int(claim.get("job_id") or 0) == jid
    jobs.reconcile_late()
    assert _off(fake)
    assert not any(call[2] == "ENABLE" for call in fake.calls)
    store.mark_late_due("v-race", "111")
    before = len(fake.calls)
    jobs.reconcile_late()
    assert _off(fake)
    assert not any(call[2] == "ENABLE" for call in fake.calls[before:])


def test_b_halt_injected_on_get_stays_off(app):
    store, jobs, fake, jid = _setup(app, initial="ENABLE", halt=False)

    def hook(kind):
        if kind == "campaign" and store.get_setting("launch_halt") != "1":
            _stop_all(lambda: fake, store)

    fake.on_get = hook
    jobs.reconcile_late()
    assert store.get_setting("launch_halt") == "1"
    fake.on_get = None
    store.mark_late_due("v-race", "111")
    jobs.reconcile_late()
    assert _off(fake)
    assert not any(call[2] == "ENABLE" for call in fake.calls)
