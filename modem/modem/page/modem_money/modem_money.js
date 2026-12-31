// The Modem page: the money that moved, the payments asked for, and the phones and websites connected.

frappe.pages["modem-money"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Modem"), single_column: true });
	wrapper.modem = new ModemPage(page);
};

frappe.pages["modem-money"].on_page_show = function (wrapper) {
	wrapper.modem && wrapper.modem.refresh();
};

const esc = (v) => frappe.utils.escape_html(v === null || v === undefined ? "" : String(v));
const call = (method, args) => frappe.call({ method: `modem.desk.${method}`, args }).then((r) => r.message);
const read = (method, args) =>
	frappe.call({ method: `modem.desk.${method}`, args, type: "GET" }).then((r) => r.message);

const ICON = {
	in: '<path d="M12 4v15M5.5 12.5 12 19l6.5-6.5"/>',
	out: '<path d="M12 20V5M5.5 11.5 12 5l6.5 6.5"/>',
	swap: '<path d="M7 7h12l-3.5-3.5M17 17H5l3.5 3.5"/>',
	ask: '<path d="M12 7v5l3.5 2"/><circle cx="12" cy="12" r="8.5"/>',
	done: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
	alert: '<path d="M12 6v8M12 18v.5"/>',
	none: '<path d="M6 12h12"/>',
};
const icon = (name) =>
	`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICON[name]}</svg>`;
const CHIP =
	'<svg class="mdm-chip" viewBox="0 0 34 26" aria-hidden="true"><rect width="34" height="26" rx="5" fill="currentColor"/><path d="M0 9h11v8H0M34 9H23v8h11M11 0v26M23 0v26" fill="none" stroke="rgba(0,0,0,.38)" stroke-width="1.3"/></svg>';

const NEEDS_YOU = ["Unmatched", "Failed", "Unparsed"];
// what a status means to someone who has never seen this app
const MESSAGE_WORDS = {
	Pending: ["Reading it", "wait"],
	Parsed: ["Not recorded yet", "wait"],
	Unmatched: ["Needs you", "wait"],
	Failed: ["Could not be recorded", "bad"],
	Unparsed: ["Could not be read", "bad"],
	Matched: ["Matched in accounts", "good"],
	Posted: ["In accounts", "good"],
	Linked: ["Other half of a transfer", ""],
	Recorded: ["Recorded", ""],
	Ignored: ["Set aside", ""],
};
const PAYMENT_WORDS = {
	Waiting: ["Waiting", "wait"],
	"Part Paid": ["Part paid", "wait"],
	Paid: ["Paid", "good"],
	Expired: ["Expired", ""],
	Cancelled: ["Cancelled", ""],
	Reversed: ["Taken back by M-Pesa", "bad"],
};
const VIEWS = [
	["money", __("Money")],
	["payments", __("Payments")],
	["connect", __("Connect")],
];
const FILTERS = {
	money: [
		["all", __("Everything")],
		["received", __("Received")],
		["attention", __("Needs you")],
		["ignored", __("Set aside")],
	],
	payments: [
		["waiting", __("Waiting")],
		["paid", __("Paid")],
		["other", __("Closed")],
		["all", __("All")],
	],
};

class ModemPage {
	constructor(page) {
		this.page = page;
		this.view = "money";
		this.filter = { money: "all", payments: "waiting" };
		this.days = 30;
		this.source = null;
		this.search = "";
		this.d = {};
		if (frappe.boot.versions?.erpnext) {
			page.add_menu_item(__("Bank Transactions"), () => frappe.set_route("List", "Bank Transaction"));
			page.add_menu_item(__("Bank Reconciliation"), () => frappe.set_route("bank-reconciliation-tool"));
		}
		page.add_menu_item(__("Settings"), () => frappe.set_route("Form", "Modem Settings"));
		page.add_menu_item(__("Sources"), () => frappe.set_route("List", "Modem Source"));
		page.add_menu_item(__("Rules"), () => frappe.set_route("List", "Modem Rule"));
		page.add_menu_item(__("Deliveries to websites"), () => frappe.set_route("List", "Modem Delivery"));
		page.add_menu_item(__("Refresh"), () => this.refresh());
		this.$ = $(`<div class="mdm">
			<div class="mdm-sims" role="group" aria-label="${__("Accounts")}"></div>
			<div class="mdm-listen" role="status"></div>
			<div class="mdm-nav" role="tablist"></div>
			<div class="mdm-view"></div>
		</div>`).appendTo(page.main);
		this.draw_nav();

		const heard = frappe.utils.debounce(() => this.on_screen() && this.refresh(true), 800);
		frappe.realtime.on("modem_money", heard);
		frappe.realtime.on("modem_payment", (p) => {
			if (p && p.status === "Paid" && this.on_screen())
				frappe.show_alert({ message: __("A payment just came in"), indicator: "green" });
			heard();
		});
		// realtime is not on every site, so look again now and then as well
		setInterval(() => this.on_screen() && !document.hidden && this.refresh(true), 30000);
	}

	on_screen() {
		return frappe.get_route()[0] === "modem-money" && !$(".mdm-drawer, .modal.show").length;
	}

	// ── shared ──
	money(value) {
		return format_currency(value || 0, this.d.currency || "KES", value % 1 ? 2 : 0);
	}

	refresh(quietly = false) {
		return read("overview", { days: this.days }).then((d) => {
			this.d = d || {};
			this.draw_sims();
			this.draw_listening();
			this.draw_nav();
			if (!quietly || !this.$.find(".mdm-view").children().length) this.draw_view();
			else if (this.view !== "connect") {
				this.draw_side();
				if (!this.start) this.load(true);
			}
		});
	}

	copy(text, what) {
		frappe.utils.copy_to_clipboard(text, __("{0} copied", [what]));
	}

	// ── top ──
	draw_sims() {
		const $s = this.$.find(".mdm-sims");
		const left = $s.scrollLeft();
		$s.empty();
		// the lines in use first, the latest heard at the front
		const order = (s) => (s.enabled ? "1" : "0") + (s.balance_at || "");
		[...(this.d.sources || [])].sort((a, b) => order(b).localeCompare(order(a))).forEach((s) => {
			const pay = s.takes_payments ? `${__(s.pay_method === "Buy Goods Till" ? "Till" : s.pay_method)} ${esc(s.pay_number)}` : "";
			const gap = s.book_balance === undefined || s.balance === null ? null : s.balance - s.book_balance;
			const foot = gap === null ? pay : Math.abs(gap) < 0.01 ? __("Books agree") : __("Books say {0}", [this.money(s.book_balance)]);
			$(`<button class="mdm-sim ${s.enabled ? "" : "is-off"} ${this.source === s.name ? "is-picked" : ""}" aria-pressed="${this.source === s.name}">
				<span class="mdm-sim-top">${CHIP}<span class="mdm-cut">${esc(s.name)}</span></span>
				<span class="mdm-sim-balance mdm-num">${s.balance === null ? (s.enabled ? __("No balance yet") : __("Off")) : this.money(s.balance)}</span>
				<span class="mdm-sim-foot"><span class="mdm-cut">${s.balance_at ? frappe.datetime.prettyDate(s.balance_at) : s.enabled ? __("Waiting for its first message") : __("Turn it on in Connect")}</span><span class="mdm-num">${foot}</span></span>
			</button>`)
				.on("click", () => {
					if (!s.enabled) return this.go("connect");
					this.source = this.source === s.name ? null : s.name;
					this.draw_sims();
					this.view === "money" ? this.load() : this.go("money");
				})
				.appendTo($s);
		});
		$(`<button class="mdm-sim-new"><b>${__("Add an account")}</b><br>${__("Another line, till or bank that sends you SMS")}</button>`)
			.on("click", () => frappe.new_doc("Modem Source"))
			.appendTo($s);
		$s.scrollLeft(left);
	}

	draw_listening() {
		const $l = this.$.find(".mdm-listen").empty();
		const seen = (this.d.devices || []).map((x) => x.last_seen).filter(Boolean).sort().pop();
		const hours = seen ? moment(frappe.datetime.now_datetime()).diff(moment(seen), "hours") : null;
		const bars = (cls) => `<span class="mdm-bars ${cls}" aria-hidden="true"><i></i><i></i><i></i><i></i></span>`;
		if (!this.d.enabled) $l.html(`${bars("is-none")}<span>${__("Modem is switched off.")}</span>`);
		else if (!seen) $l.html(`${bars("is-none")}<span>${__("No phone has sent a message yet.")}</span>`);
		else if (hours >= 12) $l.html(`${bars("is-quiet")}<span>${__("Quiet since {0}. Check that the phone is on and has data.", [frappe.datetime.prettyDate(seen)])}</span>`);
		else $l.html(`${bars("")}<span>${__("Listening. Last message {0}.", [frappe.datetime.prettyDate(seen)])}</span>`);
		if (!seen || hours >= 12)
			$(`<button class="mdm-btn">${seen ? __("See phones") : __("Connect a phone")}</button>`).on("click", () => this.go("connect")).appendTo($l);
		if (this.d.accounts && !this.d.company)
			$(`<a href="/app/modem-settings">${__("Choose a company to start recording in accounts")}</a>`).appendTo($l);
	}

	draw_nav() {
		const $n = this.$.find(".mdm-nav").empty();
		const waiting = (this.d.payments || {}).waiting;
		const counts = { money: this.d.attention, payments: waiting };
		VIEWS.forEach(([key, label]) =>
			$(`<button class="mdm-nav-tab" role="tab" aria-selected="${this.view === key}">${label}${counts[key] ? `<span class="mdm-count">${counts[key]}</span>` : ""}</button>`)
				.on("click", () => this.go(key))
				.appendTo($n)
		);
		$(`<button class="mdm-btn is-main">${__("Ask for a payment")}</button>`).on("click", () => this.ask()).appendTo($n);
	}

	go(view) {
		this.view = view;
		this.search = "";
		this.draw_nav();
		this.draw_view();
	}

	draw_view() {
		const $v = this.$.find(".mdm-view").empty();
		if (this.view === "connect") return this.draw_connect($v);
		$v.html('<div class="mdm-split"><div><div class="mdm-tools"></div><div class="mdm-feed"></div></div><aside class="mdm-side"></aside></div>');
		const $t = $v.find(".mdm-tools");
		FILTERS[this.view].forEach(([key, label]) =>
			$(`<button class="mdm-pick" aria-pressed="${this.filter[this.view] === key}">${label}</button>`)
				.on("click", (e) => {
					this.filter[this.view] = key;
					$t.find(".mdm-pick").attr("aria-pressed", "false");
					$(e.currentTarget).attr("aria-pressed", "true");
					this.load();
				})
				.appendTo($t)
		);
		$(`<input type="search" class="mdm-search" placeholder="${__("Name, code or phone")}" aria-label="${__("Search")}">`)
			.val(this.search)
			.on("input", frappe.utils.debounce((e) => { this.search = e.target.value; this.load(); }, 300))
			.appendTo($t);
		this.draw_side();
		this.load();
	}

	// ── lists ──
	load(quietly = false, more = false) {
		const view = this.view;
		this.start = more ? (this.start || 0) + 50 : 0;
		const args = { tab: this.filter[view], start: this.start, search: this.search || null };
		if (view === "money") args.source = this.source;
		const ticket = (this.ticket = (this.ticket || 0) + 1);
		return read(view === "money" ? "feed" : "payment_feed", args).then((rows) => {
			if (ticket !== this.ticket || view !== this.view) return; // a later search already answered
			const $f = this.$.find(".mdm-feed");
			$f.find(".mdm-more").remove();
			if (!more) { $f.empty(); this.day = null; }
			(rows || []).forEach((r) => this.add_row($f, r, view));
			if (!more && !(rows || []).length) this.draw_empty($f, view);
			if ((rows || []).length === 50)
				$(`<button class="mdm-btn mdm-more">${__("Show older")}</button>`).on("click", () => this.load(false, true)).appendTo($f);
		});
	}

	add_row($f, r, view) {
		const when = view === "money" ? r.transaction_date : r.paid_at || r.creation;
		const day = (when || "").slice(0, 10);
		if (day !== this.day) {
			this.day = day;
			$f.append(`<div class="mdm-day"><b>${this.day_name(day)}</b></div>`);
		}
		(view === "money" ? this.message_row(r, when) : this.payment_row(r, when)).appendTo($f);
	}

	day_name(day) {
		const m = moment(day), today = moment(frappe.datetime.get_today());
		if (!m.isValid()) return __("No date");
		const ago = today.diff(m, "days");
		if (ago === 0) return __("Today");
		if (ago === 1) return __("Yesterday");
		return m.format(m.year() === today.year() ? "dddd D MMMM" : "D MMMM YYYY");
	}

	row(mark, tone, who, sub, amount, tag, tag_tone, is_in) {
		return $(`<button class="mdm-row">
			<span class="mdm-mark ${tone}">${icon(mark)}</span>
			<span style="min-width:0">
				<span class="mdm-row-who mdm-cut" style="display:block">${who}</span>
				<span class="mdm-row-sub">${sub}</span>
			</span>
			<span class="mdm-row-end">
				<span class="mdm-row-amount mdm-num ${is_in ? "is-in" : ""}" style="display:block">${amount}</span>
				<span class="mdm-tag ${tag_tone ? "is-" + tag_tone : ""}">${tag}</span>
			</span>
		</button>`);
	}

	message_row(m, when) {
		const is_in = m.direction === "In";
		let [tag, tone] = MESSAGE_WORDS[m.status] || [m.status, ""];
		if (m.status === "Posted" && m.error) [tag, tone] = ["Entry waiting for approval", "wait"];
		if (m.payment && !NEEDS_YOU.includes(m.status)) [tag, tone] = ["Settled a payment", "good"];
		const mark = NEEDS_YOU.includes(m.status) ? "alert" : !m.amount ? "none" : m.is_transfer ? "swap" : is_in ? "in" : "out";
		const colour = NEEDS_YOU.includes(m.status) ? (tone === "bad" ? "is-bad" : "is-wait") : is_in && !m.is_transfer ? "is-in" : "";
		const amount = m.amount ? (is_in ? "+" : "−") + this.money(m.amount) : "";
		const sub = `<span class="mdm-num">${moment(when).format("HH:mm")}</span><span class="mdm-cut">${esc(m.source)}</span>`;
		return this.row(mark, colour, esc(m.counterparty || m.transaction_type || m.sender), sub, amount, __(tag), tone, is_in && !m.is_transfer)
			.on("click", () => this.open_message(m));
	}

	payment_row(p, when) {
		const [tag, tone] = PAYMENT_WORDS[p.status] || [p.status, ""];
		const mark = p.status === "Paid" ? "done" : tone === "bad" ? "alert" : tone === "wait" ? "ask" : "none";
		const colour = p.status === "Paid" ? "is-in" : tone ? `is-${tone}` : "";
		const who = p.description || p.payer_name || p.paid_by || p.phone || __("Payment");
		const from = p.paid_by || p.payer_name || p.phone || p.account_number;
		const sub = `<span class="mdm-num">${moment(when).format("HH:mm")}</span><span class="mdm-cut">${esc(from)}</span>${p.site ? `<span class="mdm-cut">${esc(p.site)}</span>` : ""}`;
		return this.row(mark, colour, esc(who), sub, this.money(p.amount), __(tag), tone).on("click", () => this.open_payment(p));
	}

	draw_empty($f, view) {
		const say = (title, text) => $(`<div class="mdm-empty"><b>${title}</b><span class="mdm-soft">${text}</span></div>`).appendTo($f);
		if (this.search) return say(__("Nothing found"), __("Try part of a name, an M-Pesa code or a phone number."));
		if (view === "payments" && this.filter.payments === "waiting") {
			const $e = say(__("No one owes you right now"), __("Ask for a payment and send the customer its link. It turns to Paid here when their M-Pesa message arrives."));
			return $(`<br><button class="mdm-btn is-main">${__("Ask for a payment")}</button>`).appendTo($e).on("click", () => this.ask());
		}
		if (this.filter[view] === "attention") return say(__("All caught up"), __("Every message was read and recorded."));
		say(__("Nothing here yet"), view === "money" ? __("M-Pesa and bank messages show up here as the phone receives them.") : __("Payments appear here once you ask for one."));
	}

	// ── side ──
	draw_side() {
		const $s = this.$.find(".mdm-side").empty();
		const p = this.d.payments || {};
		if (this.view === "payments") {
			$s.html(`<div><h3>${__("Today")}</h3><div class="mdm-sum">
				<div><span>${__("Paid")}</span><span class="mdm-num">${this.money(p.paid_today_amount)}</span></div>
				<div><span>${__("Payments")}</span><span class="mdm-num">${p.paid_today || 0}</span></div>
				<div><span>${__("Still waiting")}</span><span class="mdm-num">${p.waiting || 0}</span></div>
			</div></div>
			<div class="mdm-spend"><h3>${__("How a payment is matched")}</h3><p class="mdm-soft">${__("By the account number typed on the paybill, by the customer's phone and the exact amount, or by the M-Pesa code they type on the pay page. Anything less certain waits for you under Money.")}</p></div>`);
			return;
		}
		const t = this.d.period || {};
		const net = (t.in || 0) - (t.out || 0) - (t.charges || 0);
		$s.html(`<div>
			<div class="mdm-side-head"><h3>${__("In and out")}</h3><select aria-label="${__("Period")}">
				${[7, 30, 90].map((n) => `<option value="${n}" ${n === this.days ? "selected" : ""}>${__("Last {0} days", [n])}</option>`).join("")}
			</select></div>
			<div class="mdm-sum">
				<div><span><i class="mdm-key" style="background:var(--in)"></i>${__("In")}</span><span class="mdm-num">${this.money(t.in)}</span></div>
				<div><span><i class="mdm-key" style="background:var(--out)"></i>${__("Out")}</span><span class="mdm-num">${this.money(t.out)}</span></div>
				<div><span class="mdm-soft">${__("Charges")}</span><span class="mdm-num mdm-soft">${this.money(t.charges)}</span></div>
				<div class="is-net"><span>${__("Left over")}</span><span class="mdm-num">${this.money(net)}</span></div>
			</div>
			<div class="mdm-chart"></div>
		</div>`);
		$s.find("select").on("change", (e) => { this.days = cint(e.target.value); this.refresh(true); });
		this.draw_chart($s.find(".mdm-chart"), this.d.daily || []);
	}

	// money in above the line, money out below it
	draw_chart($c, rows) {
		if (!rows.some((r) => r.in || r.out)) return $c.html(`<p class="mdm-soft">${__("No money moved in this period.")}</p>`);
		const W = 316, H = 130;
		const most_in = Math.max(...rows.map((r) => r.in)), most_out = Math.max(...rows.map((r) => r.out));
		const step = W / rows.length, w = Math.max(Math.min(step - 2, 16), 1.5), scale = (H - 8) / (most_in + most_out), mid = 4 + most_in * scale;
		const bar = (x, v, up) => {
			if (!v) return "";
			const h = Math.max(v * scale, 2), r = Math.min(4, w / 2, h), y = up ? mid - 1 - h : mid + 1 + h, s = up ? 1 : -1;
			return `<path fill="var(--${up ? "in" : "out"})" d="M${x} ${mid - s}V${y + s * r}Q${x} ${y} ${x + r} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + s * r}V${mid - s}Z"/>`;
		};
		$c.html(`<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${__("Money in and out each day")}">
			${rows.map((r, i) => { const x = i * step + (step - w) / 2; return `<g data-i="${i}"><rect class="hit" x="${i * step}" y="0" width="${step}" height="${H}"/>${bar(x, r.in, 1)}${bar(x, r.out, 0)}</g>`; }).join("")}
			<line x1="0" x2="${W}" y1="${mid}" y2="${mid}" stroke="var(--border-color)"/></svg>
			<div class="mdm-axis"><span>${moment(rows[0].date).format("D MMM")}</span><span>${__("Today")}</span></div>`);
		const $tip = $('<div class="mdm-tip" hidden></div>').appendTo($c);
		$c.find("g").on("mouseenter", (e) => {
			const i = cint(e.currentTarget.dataset.i), r = rows[i];
			$tip.html(`<b>${moment(r.date).format("ddd D MMM")}</b><br>${__("In")} ${this.money(r.in)}<br>${__("Out")} ${this.money(r.out)}`)
				.css("left", `${Math.min(Math.max(((i + 0.5) / rows.length) * 100, 20), 80)}%`).prop("hidden", false);
		});
		$c.on("mouseleave", () => $tip.prop("hidden", true));
	}

	// ── drawer ──
	drawer(title) {
		$(".mdm-shade, .mdm-drawer").remove();
		const back = document.activeElement;
		const $shade = $('<div class="mdm-shade"></div>').appendTo(document.body);
		const $d = $(`<div class="mdm mdm-drawer" role="dialog" aria-modal="true" aria-label="${title}" tabindex="-1">
			<div class="mdm-drawer-top"><span class="mdm-soft">${title}</span><button class="mdm-btn is-bare">${__("Close")}</button></div>
			<div class="mdm-drawer-body"></div></div>`).appendTo(document.body);
		const close = () => { $shade.remove(); $d.remove(); $(document).off("keydown.mdm"); back && back.focus && back.focus(); };
		$shade.on("click", close);
		$d.find(".mdm-drawer-top button").on("click", close);
		$(document).off("keydown.mdm").on("keydown.mdm", (e) => {
			if (e.key === "Escape") close();
			if (e.key !== "Tab") return;
			const $can = $d.find("button, a[href], input, select").filter(":visible");
			if (e.shiftKey && document.activeElement === $can[0]) { e.preventDefault(); $can.last().focus(); }
			else if (!e.shiftKey && document.activeElement === $can.last()[0]) { e.preventDefault(); $can[0].focus(); }
		});
		frappe.router.once ? frappe.router.once("change", close) : null;
		$d.focus();
		return { $b: $d.find(".mdm-drawer-body"), close };
	}

	facts(rows) {
		return `<dl class="mdm-facts">${rows.filter((r) => r[1]).map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>`;
	}

	act_button($a, label, main, fn) {
		return $(`<button class="mdm-btn ${main ? "is-main" : ""}">${label}</button>`)
			.on("click", (e) => {
				const $b = $(e.currentTarget).prop("disabled", true);
				Promise.resolve(fn()).finally(() => $b.prop("disabled", false));
			})
			.appendTo($a);
	}

	open_message(m) {
		const { $b, close } = this.drawer(__("Message"));
		const is_in = m.direction === "In";
		const [tag, tone] = MESSAGE_WORDS[m.status] || [m.status, ""];
		const link = (dt, name) => `<a href="/app/${frappe.router.slug(dt)}/${encodeURIComponent(name)}">${esc(name)}</a>`;
		const settled = [
			m.matched_voucher && link(m.matched_voucher_type, m.matched_voucher),
			m.payment_entry && link("Payment Entry", m.payment_entry),
			m.journal_entry && link("Journal Entry", m.journal_entry),
		].filter(Boolean).join(", ");
		$b.html(`
			${m.amount ? `<div class="mdm-big mdm-num">${is_in ? "+" : "−"}${this.money(m.amount)}</div>` : ""}
			<div style="font-size:16px;margin-top:4px">${is_in ? __("from") : __("to")} <b>${esc(m.counterparty || m.sender)}</b></div>
			<div class="mdm-sms"><span class="mdm-soft">${esc(m.sender)}, ${moment(m.transaction_date).format("D MMM, HH:mm")}</span><p>${esc(m.message)}</p></div>
			${m.error && m.status !== "Recorded" ? `<div class="mdm-note ${tone === "bad" ? "" : "is-wait"}">${esc(m.error.split("\n")[0])}</div>` : ""}
			${this.facts([
				[__("Status"), `<span class="mdm-tag ${tone ? "is-" + tone : ""}" style="font-size:14px">${__(tag)}</span>`],
				[__("Code"), esc(m.reference)],
				[__("Kind"), esc(__(m.transaction_type || ""))],
				[__("Charges"), m.charges ? this.money(m.charges) : ""],
				[__("Balance after"), m.balance ? this.money(m.balance) : ""],
				[__("Account"), esc(m.offset_account)],
				[__("Entry"), settled],
				[__("Settled payment"), m.payment ? link("Modem Payment", m.payment) : ""],
				[__("Line"), esc(m.line_number)],
				[__("Came through"), esc(m.device_id)],
			])}
			<div class="mdm-acts"></div><div class="mdm-found"></div>`);
		const $a = $b.find(".mdm-acts");
		const done = (word) => { frappe.show_alert({ message: word, indicator: "green" }); close(); this.refresh(true); };
		const open = !["Posted", "Matched", "Linked", "Recorded"].includes(m.status);
		if (is_in && m.amount && !m.payment && m.status !== "Ignored")
			this.act_button($a, __("Use for a payment"), true, () => this.pick_payment($b.find(".mdm-found"), m, done));
		if (open && m.amount && this.d.accounts) {
			this.act_button($a, __("Create entry"), !is_in, () =>
				call("create_entry", { name: m.name }).then((r) =>
					r.status === "Failed" ? frappe.msgprint({ title: __("Could not create the entry"), message: esc((r.error || "").split("\n")[0]) }) : done(__("Entry created"))));
			this.act_button($a, __("Match an entry"), false, () => this.pick_voucher($b.find(".mdm-found"), m, done));
		}
		if (open && m.status !== "Ignored") this.act_button($a, __("Set aside"), false, () => call("ignore", { name: m.name }).then(() => done(__("Set aside"))));
		this.act_button($a, __("Open record"), false, () => { close(); frappe.set_route("Form", "Modem Message", m.name); });
	}

	pick_list($f, title, rows, none) {
		$f.html(`<h3 style="font-size:16px;margin:26px 0 4px">${title}</h3>${rows.length ? "" : `<p class="mdm-soft">${none}</p>`}`);
		return (who, sub, amount, fn) =>
			$(`<button class="mdm-ask-item"><b class="mdm-cut">${who}</b><span class="mdm-num">${amount}</span><span class="mdm-soft mdm-cut">${sub}</span></button>`)
				.on("click", fn).appendTo($f);
	}

	pick_payment($f, m, done) {
		return read("open_payments", { message: m.name }).then((rows) => {
			const add = this.pick_list($f, __("Which payment is this for?"), rows, __("No payment is waiting."));
			rows.forEach((p) => add(esc(p.description || p.payer_name || p.phone || p.account_number), esc([p.payer_name, p.phone].filter(Boolean).join(", ") || p.account_number), this.money(p.amount - p.paid_amount), () =>
				frappe.confirm(__("Use {0} from {1} for this payment?", [this.money(m.amount), esc(m.counterparty)]), () =>
					call("give", { message: m.name, payment: p.name }).then(() => done(__("Payment settled"))))));
		});
	}

	pick_voucher($f, m, done) {
		return read("match_candidates", { name: m.name }).then((rows) => {
			const add = this.pick_list($f, __("Which entry is this?"), rows, __("No open Payment Entry or Journal Entry of this amount is near this date. Create the entry instead."));
			rows.forEach((c) => add(esc(c.name), esc([frappe.datetime.str_to_user(c.date), c.party_name].filter(Boolean).join(", ")), this.money(c.amount), () =>
				call("match", { name: m.name, voucher_type: c.doctype, voucher: c.name }).then(() => done(__("Matched")))));
		});
	}

	open_payment(p) {
		const { $b, close } = this.drawer(__("Payment"));
		const [tag, tone] = PAYMENT_WORDS[p.status] || [p.status, ""];
		const live = ["Waiting", "Part Paid"].includes(p.status);
		const left = p.amount - (p.paid_amount || 0);
		$b.html(`
			<div class="mdm-big mdm-num">${this.money(p.amount)}</div>
			<div style="font-size:16px;margin-top:4px">${esc(p.description || p.payer_name || "")}</div>
			<div class="mdm-note ${p.status === "Paid" ? "is-good" : tone === "bad" ? "" : "is-wait"}">${
				p.status === "Paid" ? __("Paid by {0}, {1}.", [esc(p.paid_by || __("the customer")), moment(p.paid_at).format("D MMM HH:mm")])
				: p.status === "Part Paid" ? __("{0} has come in. {1} to go.", [this.money(p.paid_amount), this.money(left)])
				: p.status === "Waiting" ? __("Waiting until {0}.", [moment(p.expires_at).format("D MMM HH:mm")])
				: p.status === "Expired" ? __("Its time ran out. Money that arrives late is still matched for a week.")
				: __(tag) + "."}</div>
			${live ? `<div>${__("Send this link to the customer")}<div class="mdm-copy"><code class="mdm-cut">${esc(p.pay_url)}</code><button class="mdm-btn">${__("Copy")}</button></div></div>` : ""}
			${this.facts([
				[__("Phone"), esc(p.phone)],
				[__("Customer"), esc(p.payer_name)],
				[__("Account number"), esc(p.account_number)],
				[__("M-Pesa code"), esc(p.mpesa_code)],
				[__("Matched by"), esc(__(p.matched_by || ""))],
				[__("Customer typed"), p.status !== "Paid" ? esc(p.claimed_code) : ""],
				[__("Reference"), esc(p.reference)],
				[__("For"), p.reference_name ? `<a href="/app/${frappe.router.slug(p.reference_doctype)}/${encodeURIComponent(p.reference_name)}">${esc(p.reference_name)}</a>` : ""],
				[__("Asked by"), esc(p.site)],
				[__("Asked"), moment(p.creation).format("D MMM YYYY, HH:mm")],
			])}
			<div class="mdm-acts"></div>`);
		$b.find(".mdm-copy button").on("click", () => this.copy(p.pay_url, __("Link")));
		const $a = $b.find(".mdm-acts");
		if (live) this.act_button($a, __("Share on WhatsApp"), true, () => window.open(whatsapp_link(p, this.money(left)), "_blank", "noopener"));
		if (["Waiting", "Expired"].includes(p.status))
			this.act_button($a, __("Cancel payment"), false, () => call("cancel_payment", { name: p.name }).then(() => { close(); this.refresh(true); frappe.show_alert({ message: __("Payment cancelled"), indicator: "green" }); }));
		this.act_button($a, __("Open record"), false, () => { close(); frappe.set_route("Form", "Modem Payment", p.name); });
	}

	ask() {
		if (this.d.sources && !this.d.sources.some((s) => s.enabled && s.takes_payments)) {
			this.go("connect");
			return frappe.show_alert({ message: __("First say which number customers pay."), indicator: "orange" }, 7);
		}
		const d = new frappe.ui.Dialog({
			title: __("Ask for a payment"),
			fields: [
				{ fieldname: "amount", fieldtype: "Currency", label: __("Amount"), reqd: 1 },
				{ fieldname: "description", fieldtype: "Data", label: __("What it is for"), description: __("The customer sees this.") },
				{ fieldname: "phone", fieldtype: "Data", label: __("Phone they will pay from"), description: __("With it, the payment is matched without a code.") },
				{ fieldname: "payer_name", fieldtype: "Data", label: __("Customer's name") },
			],
			primary_action_label: __("Ask for a payment"),
			primary_action: (v) => {
				d.disable_primary_action();
				call("ask", v)
					.then((p) => { d.hide(); this.filter.payments = "waiting"; this.go("payments"); this.refresh(true); this.open_payment(p); })
					.catch(() => d.enable_primary_action());
			},
		});
		d.show();
	}

	// ── connect ──
	draw_connect($v) {
		read("connections").then((c) => {
			if (this.view !== "connect") return;
			$v.empty();
			const $c = $('<div class="mdm-connect"></div>').appendTo($v);
			const part = (title, text) => {
				const $s = $(`<section><div><h3>${title}</h3><p>${text}</p></div><div></div></section>`).appendTo($c);
				return $s.children().last();
			};
			const line = ($s, name, sub, tag, tone, label, fn) => {
				const $l = $(`<div class="mdm-line"><div><b>${name}</b><div class="mdm-soft mdm-cut">${sub}</div></div><span class="mdm-tag ${tone ? "is-" + tone : ""}">${tag}</span></div>`).appendTo($s);
				if (label) $(`<button class="mdm-btn">${label}</button>`).on("click", fn).appendTo($l);
			};

			const $where = part(__("Where customers pay"), __("The till, paybill or phone number whose M-Pesa messages reach your phone."));
			c.sources.forEach((s) =>
				line($where, esc(s.name) + (s.line_number ? ` <span class="mdm-soft">${esc(s.line_number)}</span>` : ""), s.takes_payments ? `${esc(__(s.pay_method))} ${esc(s.pay_number)}${s.pay_name ? ", " + esc(s.pay_name) : ""}` : __("Customers are not told to pay here"),
					s.enabled ? __("On") : __("Off"), s.enabled ? "good" : "", __("Set up"), () => this.edit_source(s)));

			const $phones = part(__("Phones"), __("The Modem app on a phone, or a GSM modem on a computer, passes messages here as they arrive."));
			c.phones.forEach((p) => {
				const quiet = !p.last_seen || moment(frappe.datetime.now_datetime()).diff(moment(p.last_seen), "hours") >= 2;
				line($phones, esc(p.label), p.last_seen ? __("Last checked in {0}", [frappe.datetime.prettyDate(p.last_seen)]) : __("Has not checked in yet"), quiet ? __("Quiet") : __("Connected"), quiet ? "wait" : "good");
			});
			if (c.manager) $(`<button class="mdm-btn mdm-add">${__("Connect a phone")}</button>`).on("click", () => this.connect_phone()).appendTo($phones);

			const $sites = part(__("Websites and apps"), __("Any website can ask for payments here and be told the moment they arrive, much as it would with Daraja."));
			c.sites.forEach((s) =>
				line($sites, esc(s.name), esc(s.site_url || s.callback_url || s.key_hint), s.enabled ? __("On") : __("Off"), s.enabled ? "good" : "", __("Open"), () => frappe.set_route("Form", "Modem Connected Site", s.name)));
			if (c.manager) $(`<button class="mdm-btn mdm-add">${__("Connect a website")}</button>`).on("click", () => this.connect_site()).appendTo($sites);
			else if (!c.sites.length) $sites.append(`<p>${__("Ask a system manager to connect a website.")}</p>`);
		});
	}

	edit_source(s) {
		const takes = "eval:doc.takes_payments";
		const d = new frappe.ui.Dialog({
			title: s.name,
			fields: [
				{ fieldname: "enabled", fieldtype: "Check", label: __("Read messages from {0}", [s.name]), default: s.enabled },
				{ fieldname: "line_number", fieldtype: "Data", label: __("Phone number of this line"), default: s.line_number, depends_on: `eval:${s.parser === "M-Pesa"}`, description: __("Only with two M-PESA lines, each with its own source. The phone app says which SIM has which number.") },
				{ fieldname: "takes_payments", fieldtype: "Check", label: __("Customers can pay here"), default: s.takes_payments },
				{ fieldname: "pay_method", fieldtype: "Select", label: __("How they pay"), options: "Buy Goods Till\nPaybill\nSend Money\nPochi La Biashara", default: s.pay_method || "Buy Goods Till", depends_on: takes },
				{ fieldname: "pay_number", fieldtype: "Data", label: __("Till, paybill or phone number"), default: s.pay_number, depends_on: takes, mandatory_depends_on: takes },
				{ fieldname: "pay_account", fieldtype: "Data", label: __("Fixed account number"), default: s.pay_account, depends_on: "eval:doc.takes_payments && doc.pay_method=='Paybill'", description: __("Only for a bank's paybill. Left empty, each payment gets its own number, which matches it exactly.") },
				{ fieldname: "pay_name", fieldtype: "Data", label: __("Name M-Pesa shows"), default: s.pay_name, depends_on: takes, description: __("So the customer knows they are paying the right place.") },
			],
			primary_action_label: __("Save"),
			primary_action: (v) => call("save_source", { ...v, name: s.name }).then(() => { d.hide(); frappe.show_alert({ message: __("Saved"), indicator: "green" }); this.refresh(); }),
		});
		d.show();
	}

	secrets(title, intro, rows, code) {
		const d = new frappe.ui.Dialog({ title, size: "large", fields: [{ fieldname: "h", fieldtype: "HTML" }] });
		const $h = d.fields_dict.h.$wrapper.html(`<p>${intro}</p>`);
		rows.filter((r) => r[1]).forEach(([label, value]) =>
			$(`<div style="margin-top:14px">${label}<div class="mdm-copy" style="border:1px solid var(--border-color)"><code class="mdm-cut">${esc(value)}</code><button class="mdm-btn">${__("Copy")}</button></div></div>`)
				.appendTo($h).find("button").on("click", () => this.copy(value, label)));
		if (code) $h.append(`<div style="margin-top:18px">${__("Try it")}</div><pre class="mdm-code">${esc(code)}</pre>`);
		d.set_primary_action(__("I have saved these"), () => d.hide());
		d.show();
	}

	connect_phone() {
		frappe.prompt({ fieldname: "label", fieldtype: "Data", label: __("Name this phone"), reqd: 1, default: __("Shop phone") }, (v) =>
			call("connect_phone", v).then((p) => {
				this.secrets(__("Type these into the Modem app"), __("On the phone, open Modem, then Settings. The secret is shown only now."),
					[[__("Site address"), p.address], [__("API key"), p.key], [__("API secret"), p.secret]]);
				this.draw_view();
			}), __("Connect a phone"), __("Connect a phone"));
	}

	connect_site() {
		const d = new frappe.ui.Dialog({
			title: __("Connect a website"),
			fields: [
				{ fieldname: "site_name", fieldtype: "Data", label: __("Name"), reqd: 1 },
				{ fieldname: "site_url", fieldtype: "Data", label: __("Its address"), description: __("Such as https://shop.example.com. Customers are sent back only to this address.") },
				{ fieldname: "callback_url", fieldtype: "Data", label: __("Where to send payments"), description: __("The page on that website that is told when money arrives. Leave empty if it will ask instead.") },
				{ fieldname: "callback_format", fieldtype: "Select", label: __("Format"), options: "Modem\nDaraja C2B", default: "Modem", description: __("Choose Daraja C2B if the website already understands Safaricom's confirmation.") },
				{ fieldname: "send", fieldtype: "Select", label: __("Tell it about"), options: "Payments it asked for\nEvery payment received", default: "Payments it asked for" },
			],
			primary_action_label: __("Connect"),
			primary_action: (v) => call("connect_site", v).then((s) => {
				d.hide();
				this.secrets(__("{0} is connected", [esc(s.name)]), __("Put these in the website's settings. They are shown only now."),
					[[__("Key"), s.key], [__("Signing secret"), s.secret]],
					`curl -X POST ${s.address}/api/method/modem.pay.create \\\n  -H "X-Modem-Key: YOUR_KEY" -H "Content-Type: application/json" \\\n  -d '{"amount": 1500, "id": "order-77", "phone": "0712345678"}'`);
				this.draw_view();
			}),
		});
		d.show();
	}
}

function whatsapp_link(p, amount) {
	const text = __("Please pay {0}{1} here: {2}", [amount, p.description ? " " + __("for {0}", [p.description]) : "", p.pay_url]);
	const phone = (p.phone || "").replace(/\D/g, "");
	return `https://wa.me/${phone}?text=${encodeURIComponent(text.replace(/<[^>]*>/g, "").replace(/&nbsp;/g, " "))}`;
}
