// The Modem page: what came in and went out, each account's balance, and the messages to deal with.

frappe.pages["modem"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Modem"), single_column: true });
	wrapper.modem = new ModemPage(page);
};

frappe.pages["modem"].on_page_show = function (wrapper) {
	wrapper.modem && wrapper.modem.refresh();
};

const STATUS_COLORS = {
	Pending: "orange",
	Parsed: "blue",
	Unmatched: "orange",
	Matched: "green",
	Posted: "green",
	Linked: "cyan",
	Ignored: "gray",
	Unparsed: "yellow",
	Failed: "red",
};

const TABS = [
	["attention", __("Needs you")],
	["matched", __("Matched")],
	["posted", __("Posted")],
	["ignored", __("Set aside")],
	["all", __("All")],
];

class ModemPage {
	constructor(page) {
		this.page = page;
		this.tab = "attention";
		this.days = 30;
		this.source = null;
		this.search = "";
		this.start = 0;
		this.make();
	}

	make() {
		this.page.set_primary_action(__("Refresh"), () => this.refresh(), "refresh");
		this.page.add_menu_item(__("Modem Settings"), () => frappe.set_route("Form", "Modem Settings"));
		this.page.add_menu_item(__("Sources"), () => frappe.set_route("List", "Modem Source"));
		this.page.add_menu_item(__("Rules"), () => frappe.set_route("List", "Modem Rule"));
		this.page.add_menu_item(__("All messages"), () => frappe.set_route("List", "Modem Message"));
		this.page.add_inner_button(__("Bank Reconciliation"), () =>
			frappe.set_route("bank-reconciliation-tool")
		);
		this.period = this.page.add_select(__("Period"), [
			{ label: __("Last 7 days"), value: 7 },
			{ label: __("Last 30 days"), value: 30 },
			{ label: __("Last 90 days"), value: 90 },
		]);
		$(this.period).val(30).on("change", () => {
			this.days = cint($(this.period).val());
			this.load_overview();
		});

		this.$body = $(`<div class="modem-page">
			<style>${MODEM_CSS}</style>
			<div class="modem-banner"></div>
			<div class="modem-kpis"></div>
			<div class="modem-grid">
				<div class="modem-card modem-chart-card">
					<div class="modem-card-head"><span>${__("Money in and out")}</span><span class="modem-muted modem-chart-note"></span></div>
					<div class="modem-chart"></div>
				</div>
				<div class="modem-card modem-devices-card">
					<div class="modem-card-head"><span>${__("Phones and modems")}</span></div>
					<div class="modem-devices"></div>
				</div>
			</div>
			<div class="modem-section-title">${__("Accounts")}</div>
			<div class="modem-sources"></div>
			<div class="modem-card modem-feed-card">
				<div class="modem-feed-head">
					<div class="modem-tabs"></div>
					<div class="modem-feed-tools">
						<input type="search" class="form-control input-xs modem-search" placeholder="${__("Search name, reference or text")}">
					</div>
				</div>
				<div class="modem-feed"></div>
				<div class="modem-more"><button class="btn btn-default btn-xs">${__("Show more")}</button></div>
			</div>
		</div>`).appendTo(this.page.main);

		this.$body.find(".modem-search").on(
			"input",
			frappe.utils.debounce((e) => {
				this.search = e.target.value;
				this.load_feed();
			}, 300)
		);
		this.$body.find(".modem-more button").on("click", () => this.load_feed(true));
		this.render_tabs();
	}

	refresh() {
		this.load_overview();
		this.load_feed();
	}

	money(value) {
		return format_currency(value || 0, this.currency, 0);
	}

	load_overview() {
		frappe.call("modem.desk.overview", { days: this.days }).then((r) => {
			const d = r.message || {};
			this.currency = d.currency;
			this.render_banner(d);
			this.render_kpis(d);
			this.render_chart(d);
			this.render_sources(d.sources || []);
			this.render_devices(d.devices || []);
			this.render_tabs(d);
		});
	}

	render_banner(d) {
		const notes = [];
		if (!d.enabled || !d.company) {
			notes.push(__("Modem is off. Turn it on and pick a company in {0}.", [
				`<a href="/app/modem-settings">${__("Modem Settings")}</a>`,
			]));
		} else if (!d.recording) {
			notes.push(__("Bank Transactions are not being recorded, so nothing is reconciled. Turn on Record Bank Transactions in {0}.", [
				`<a href="/app/modem-settings">${__("Modem Settings")}</a>`,
			]));
		}
		const missing = (d.sources || []).filter((s) => s.enabled && !s.bank_account);
		if (d.recording && missing.length) {
			notes.push(__("Set a Bank Account on {0} so its messages become Bank Transactions.", [
				missing.map((s) => `<a href="/app/modem-source/${encodeURIComponent(s.name)}">${frappe.utils.escape_html(s.name)}</a>`).join(", "),
			]));
		}
		this.$body.find(".modem-banner").html(
			notes.map((n) => `<div class="modem-note">${n}</div>`).join("")
		);
	}

	render_kpis(d) {
		const p = d.period || {};
		const t = d.today || {};
		const net = (p.in || 0) - (p.out || 0) - (p.charges || 0);
		const kpi = (label, value, sub, cls = "", tab = "") => `
			<div class="modem-kpi ${cls}" ${tab ? `data-tab="${tab}"` : ""}>
				<div class="modem-kpi-label">${label}</div>
				<div class="modem-kpi-value">${value}</div>
				<div class="modem-kpi-sub">${sub}</div>
			</div>`;
		this.$body.find(".modem-kpis").html(
			kpi(__("Money in"), this.money(p.in), __("Today {0}", [this.money(t.in)]), "is-in") +
				kpi(__("Money out"), this.money(p.out), __("Today {0}", [this.money(t.out)]), "is-out") +
				kpi(__("Charges"), this.money(p.charges), __("Net {0}", [this.money(net)])) +
				kpi(
					__("Needs you"),
					d.attention || 0,
					d.attention ? __("Unmatched, failed or unread") : __("All clear"),
					d.attention ? "is-alert" : "is-clear",
					"attention"
				)
		);
		this.$body.find(".modem-kpi[data-tab]").on("click", (e) => {
			this.set_tab($(e.currentTarget).data("tab"));
		});
	}

	render_chart(d) {
		const rows = d.daily || [];
		const $c = this.$body.find(".modem-chart").empty();
		this.$body.find(".modem-chart-note").text(__("{0} entries", [(d.period || {}).count || 0]));
		if (!rows.some((r) => r.in || r.out)) {
			$c.html(`<div class="modem-empty">${__("No money recorded in this period yet.")}</div>`);
			return;
		}
		new frappe.Chart($c[0], {
			type: "bar",
			height: 220,
			colors: ["#16a34a", "#dc2626"],
			data: {
				labels: rows.map((r) => frappe.datetime.str_to_user(r.date).slice(0, 5)),
				datasets: [
					{ name: __("In"), values: rows.map((r) => r.in) },
					{ name: __("Out"), values: rows.map((r) => r.out) },
				],
			},
			axisOptions: { xIsSeries: 1, shortenYAxisNumbers: 1 },
			barOptions: { spaceRatio: 0.4 },
			tooltipOptions: { formatTooltipY: (v) => this.money(v) },
		});
	}

	render_sources(sources) {
		const $s = this.$body.find(".modem-sources").empty();
		if (!sources.length) {
			$s.html(`<div class="modem-empty">${__("No sources yet. {0}", [
				`<a href="/app/modem-source/new">${__("Add one")}</a>`,
			])}</div>`);
			return;
		}
		sources.forEach((s) => {
			const $card = $(`<div class="modem-source ${s.enabled ? "" : "is-off"} ${this.source === s.name ? "is-picked" : ""}">
				<div class="modem-source-top">
					<span class="modem-source-name">${frappe.utils.escape_html(s.name)}</span>
					${s.enabled ? "" : `<span class="indicator-pill gray">${__("Off")}</span>`}
					${s.attention ? `<span class="indicator-pill orange">${s.attention}</span>` : ""}
				</div>
				<div class="modem-source-balance">${s.balance === null ? "&ndash;" : this.money(s.balance)}</div>
				<div class="modem-muted">${s.balance_at ? __("Balance per SMS, {0}", [frappe.datetime.comment_when(s.balance_at)]) : __("No balance seen yet")}</div>
				<div class="modem-muted modem-ellipsis">${frappe.utils.escape_html(s.bank_account || s.account || __("No account set"))}</div>
			</div>`).appendTo($s);
			$card.on("click", () => {
				this.source = this.source === s.name ? null : s.name;
				this.$body.find(".modem-source").removeClass("is-picked");
				if (this.source) $card.addClass("is-picked");
				this.load_feed();
			});
		});
	}

	render_devices(devices) {
		const $d = this.$body.find(".modem-devices").empty();
		if (!devices.length) {
			$d.html(`<div class="modem-empty">${__("Nothing has sent messages yet. Install the phone app or the modem bridge.")}</div>`);
			return;
		}
		devices.forEach((d) => {
			const stale = d.last_seen && moment().diff(moment(d.last_seen), "hours") > 24;
			$d.append(`<div class="modem-device">
				<span class="indicator ${stale ? "orange" : "green"}"></span>
				<div class="modem-device-text">
					<div class="modem-ellipsis">${frappe.utils.escape_html(d.device_id)}</div>
					<div class="modem-muted">${__("{0} messages, last {1}", [d.messages, frappe.datetime.comment_when(d.last_seen)])}</div>
				</div>
			</div>`);
		});
	}

	render_tabs(d) {
		const counts = (d && d.statuses) || {};
		const attention = d ? d.attention : null;
		const $t = this.$body.find(".modem-tabs").empty();
		TABS.forEach(([key, label]) => {
			const n = key === "attention" ? attention : key === "matched" ? counts.Matched : null;
			$(`<button class="modem-tab ${this.tab === key ? "is-active" : ""}">${label}${n ? ` <span class="modem-count">${n}</span>` : ""}</button>`)
				.on("click", () => this.set_tab(key))
				.appendTo($t);
		});
	}

	set_tab(tab) {
		this.tab = tab;
		this.$body.find(".modem-tab").each((i, el) => $(el).toggleClass("is-active", TABS[i][0] === tab));
		this.load_feed();
		this.$body.find(".modem-feed-card")[0].scrollIntoView({ behavior: "smooth", block: "start" });
	}

	load_feed(more = false) {
		this.start = more ? this.start + 50 : 0;
		frappe.call("modem.desk.feed", {
			tab: this.tab,
			source: this.source,
			start: this.start,
			search: this.search || null,
		}).then((r) => {
			const rows = r.message || [];
			if (!more) this.$body.find(".modem-feed").empty();
			this.render_rows(rows);
			this.$body.find(".modem-more").toggle(rows.length === 50);
		});
	}

	render_rows(rows) {
		const $f = this.$body.find(".modem-feed");
		if (!rows.length && !this.start) {
			$f.html(`<div class="modem-empty">${this.tab === "attention" ? __("Nothing needs you. Every message is matched or posted.") : __("No messages here.")}</div>`);
			return;
		}
		rows.forEach((m) => $f.append(this.row(m)));
	}

	row(m) {
		const incoming = m.direction === "In";
		const who = m.counterparty || m.party || m.transaction_type || m.sender || "";
		const settled = m.matched_voucher || m.payment_entry || m.journal_entry;
		const settled_type = m.matched_voucher ? m.matched_voucher_type : m.payment_entry ? "Payment Entry" : "Journal Entry";
		const actionable = ["Unmatched", "Failed", "Unparsed", "Parsed", "Pending"].includes(m.status);
		const $r = $(`<div class="modem-row">
			<div class="modem-row-main">
				<div class="modem-row-top">
					<span class="modem-who modem-ellipsis">${frappe.utils.escape_html(who) || __("Unknown")}</span>
					<span class="modem-amount ${incoming ? "is-in" : "is-out"}">${incoming ? "+" : "&minus;"}${this.money(m.amount)}</span>
				</div>
				<div class="modem-row-meta">
					<span class="indicator-pill ${STATUS_COLORS[m.status] || "gray"}">${__(m.status)}</span>
					<span>${frappe.utils.escape_html(m.source)}</span>
					${m.reference ? `<span class="modem-ref">${frappe.utils.escape_html(m.reference)}</span>` : ""}
					<span>${frappe.datetime.str_to_user(m.transaction_date)}</span>
					${m.charges ? `<span>${__("Charges {0}", [this.money(m.charges)])}</span>` : ""}
					${settled ? `<a href="/app/${frappe.router.slug(settled_type)}/${encodeURIComponent(settled)}">${frappe.utils.escape_html(settled)}</a>` : ""}
				</div>
				${m.error && m.status !== "Matched" ? `<div class="modem-error modem-ellipsis">${frappe.utils.escape_html(m.error.split("\n")[0])}</div>` : ""}
				<div class="modem-message">${frappe.utils.escape_html(m.message || "")}</div>
			</div>
			<div class="modem-row-actions"></div>
		</div>`);
		const $a = $r.find(".modem-row-actions");
		const btn = (label, cls, fn) => $(`<button class="btn btn-xs ${cls}">${label}</button>`).on("click", (e) => { e.stopPropagation(); fn(); }).appendTo($a);
		if (actionable && m.amount) {
			btn(__("Match"), "btn-default", () => this.match_dialog(m));
			btn(__("Create entry"), "btn-primary", () => this.act("modem.desk.create_entry", m, __("Making the entry...")));
		}
		if (actionable) btn(__("Set aside"), "btn-default", () => this.act("modem.desk.ignore", m));
		btn(__("Open"), "btn-default", () => frappe.set_route("Form", "Modem Message", m.name));
		$r.find(".modem-row-main").on("click", () => $r.toggleClass("is-open"));
		return $r;
	}

	act(method, m, message) {
		frappe.call({ method, args: { name: m.name }, freeze: !!message, freeze_message: message }).then((r) => {
			const res = r.message || {};
			frappe.show_alert({
				message: res.error ? res.error.split("\n")[0] : __("{0}: {1}", [m.name, __(res.status)]),
				indicator: res.status === "Failed" ? "red" : "green",
			});
			this.refresh();
		});
	}

	match_dialog(m) {
		frappe.call("modem.desk.match_candidates", { name: m.name }).then((r) => {
			const found = r.message || [];
			const d = new frappe.ui.Dialog({
				title: __("Match {0} {1}", [m.direction === "In" ? __("received") : __("paid"), this.money(m.amount)]),
				size: "large",
				fields: [{ fieldtype: "HTML", fieldname: "list" }],
			});
			const $l = d.fields_dict.list.$wrapper;
			if (!found.length) {
				$l.html(`<div class="modem-empty">${__("No uncleared Payment Entry or Journal Entry for this amount on this account near this date. Create the entry instead.")}</div>`);
			}
			found.forEach((c) => {
				$(`<div class="modem-candidate">
					<div>
						<div><b>${c.doctype}</b> ${frappe.utils.escape_html(c.name)}</div>
						<div class="modem-muted">${frappe.datetime.str_to_user(c.date)} ${c.reference ? "&middot; " + frappe.utils.escape_html(c.reference) : ""} ${c.party_name ? "&middot; " + frappe.utils.escape_html(c.party_name) : ""}</div>
					</div>
					<button class="btn btn-xs btn-primary">${__("Match")}</button>
				</div>`)
					.appendTo($l)
					.find("button")
					.on("click", () =>
						frappe.call("modem.desk.match", { name: m.name, voucher_type: c.doctype, voucher: c.name }).then(() => {
							d.hide();
							frappe.show_alert({ message: __("Matched to {0}", [c.name]), indicator: "green" });
							this.refresh();
						})
					);
			});
			d.show();
		});
	}
}

const MODEM_CSS = `
.modem-page { padding: 4px 0 40px; }
.modem-note { background: var(--yellow-highlight-color, #fff7d6); color: var(--text-color); border-radius: 10px; padding: 10px 14px; margin-bottom: 10px; font-size: 13px; }
.modem-kpis { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px; }
.modem-kpi { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 12px; padding: 14px 16px; }
.modem-kpi[data-tab] { cursor: pointer; }
.modem-kpi-label { font-size: 12px; color: var(--text-muted); text-transform: uppercase; letter-spacing: .04em; }
.modem-kpi-value { font-size: 22px; font-weight: 600; margin: 4px 0 2px; }
.modem-kpi-sub { font-size: 12px; color: var(--text-muted); }
.modem-kpi.is-in .modem-kpi-value { color: var(--green-600, #16a34a); }
.modem-kpi.is-out .modem-kpi-value { color: var(--red-600, #dc2626); }
.modem-kpi.is-alert { border-color: var(--orange-300, #fdba74); background: var(--orange-50, #fff7ed); }
.modem-kpi.is-alert .modem-kpi-value { color: var(--orange-600, #ea580c); }
.modem-kpi.is-clear .modem-kpi-value { color: var(--green-600, #16a34a); }
.modem-grid { display: grid; grid-template-columns: 2fr 1fr; gap: 12px; margin-bottom: 12px; }
.modem-card { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 12px; padding: 14px 16px; min-width: 0; }
.modem-card-head { display: flex; justify-content: space-between; font-weight: 600; margin-bottom: 8px; }
.modem-section-title { font-weight: 600; margin: 18px 0 8px; }
.modem-sources { display: grid; grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 12px; margin-bottom: 18px; }
.modem-source { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 12px; padding: 12px 14px; cursor: pointer; min-width: 0; transition: border-color .15s; }
.modem-source:hover { border-color: var(--gray-400); }
.modem-source.is-picked { border-color: var(--primary); box-shadow: 0 0 0 1px var(--primary); }
.modem-source.is-off { opacity: .6; }
.modem-source-top { display: flex; gap: 6px; align-items: center; }
.modem-source-name { font-weight: 600; flex: 1; }
.modem-source-balance { font-size: 18px; font-weight: 600; margin: 6px 0 2px; }
.modem-muted { color: var(--text-muted); font-size: 12px; }
.modem-ellipsis { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.modem-device { display: flex; gap: 10px; align-items: flex-start; padding: 6px 0; border-bottom: 1px solid var(--border-color); }
.modem-device:last-child { border-bottom: 0; }
.modem-device .indicator { margin-top: 6px; }
.modem-device-text { min-width: 0; }
.modem-feed-card { padding: 0; }
.modem-feed-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; flex-wrap: wrap; padding: 10px 14px; border-bottom: 1px solid var(--border-color); }
.modem-tabs { display: flex; gap: 4px; flex-wrap: wrap; }
.modem-tab { border: 0; background: transparent; padding: 6px 10px; border-radius: 8px; color: var(--text-muted); font-size: 13px; }
.modem-tab.is-active { background: var(--control-bg); color: var(--text-color); font-weight: 600; }
.modem-count { background: var(--orange-100, #ffedd5); color: var(--orange-700, #c2410c); border-radius: 10px; padding: 0 6px; font-size: 11px; margin-left: 2px; }
.modem-search { width: 260px; max-width: 100%; }
.modem-row { display: flex; gap: 12px; padding: 12px 14px; border-bottom: 1px solid var(--border-color); align-items: flex-start; }
.modem-row:hover { background: var(--subtle-fg, var(--fg-hover-color)); }
.modem-row-main { flex: 1; min-width: 0; cursor: pointer; }
.modem-row-top { display: flex; justify-content: space-between; gap: 12px; }
.modem-who { font-weight: 600; }
.modem-amount { font-weight: 600; white-space: nowrap; font-variant-numeric: tabular-nums; }
.modem-amount.is-in { color: var(--green-600, #16a34a); }
.modem-amount.is-out { color: var(--red-600, #dc2626); }
.modem-row-meta { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: center; color: var(--text-muted); font-size: 12px; margin-top: 4px; }
.modem-ref { font-family: var(--font-family-monospace, monospace); }
.modem-error { color: var(--red-600, #dc2626); font-size: 12px; margin-top: 4px; }
.modem-message { display: none; white-space: pre-wrap; font-size: 12px; color: var(--text-muted); background: var(--control-bg); border-radius: 8px; padding: 8px 10px; margin-top: 8px; }
.modem-row.is-open .modem-message { display: block; }
.modem-row-actions { display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; max-width: 320px; }
.modem-more { text-align: center; padding: 10px; }
.modem-empty { color: var(--text-muted); padding: 24px; text-align: center; }
.modem-candidate { display: flex; justify-content: space-between; align-items: center; gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--border-color); }
@media (max-width: 991px) {
	.modem-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); }
	.modem-grid { grid-template-columns: 1fr; }
}
@media (max-width: 575px) {
	.modem-row { flex-direction: column; }
	.modem-row-actions { max-width: none; justify-content: flex-start; }
	.modem-search { width: 100%; }
}
`;
