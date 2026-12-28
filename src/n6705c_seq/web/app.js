"use strict";

(() => {
  const LIST_VERIFIED = true; // List mode verified on N6781A (2026-11-19); false locks the tab
  const listeners = new Map();
  const tabs = [];
  const BUSY_STATES = ["power", "draining", "closing", "fault"];
  const panes = new Map([["seq", {}], ["list", {}]]); // analysis.js adds "analysis" when config enables it
  let currentTab = "seq", switching = false;
  const results = [];
  let strings = {};
  let ready = false;
  const emit = (type, ...args) => {
    for (const fn of listeners.get(type) || []) fn(...args);
  };
  const App = window.App = {
    api: null,
    lang: "zh", theme: null, busy: false, kind: null, config: {},
    state: "idle", gen: 0, stateSeq: -1, powerAllowed: true,
    t(key) { return strings[key]?.[this.lang === "en" ? 1 : 0] ?? key; },
    on(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    register(tab) {
      tabs.push(tab);
      if (ready) Promise.resolve().then(() => tab.init()).catch(showError);
    },
    showResult(kind, title, text) {
      // A modal would make Stop inert, so messages during a run go into the page instead.
      const notice = document.getElementById("run-notice"), body = document.getElementById("run-notice-text");
      if ((App.busy || kind === "warning") && notice && body) {
        body.textContent += `${body.textContent ? "\n\n" : ""}${title}\n${text}`;
        notice.hidden = false;
        refit();
        return;
      }
      const dialog = document.getElementById("result-dialog");
      if (dialog.open) { results.push([kind, title, text]); return; }
      dialog.dataset.kind = kind;
      document.getElementById("result-title").textContent = title;
      document.getElementById("result-text").textContent = text;
      if (!dialog.open) dialog.showModal();
    },
    addTab(name, hooks) {
      panes.set(name, hooks);
      document.getElementById(`tab-${name}`).addEventListener("click", () => selectTab(name));
    },
    selectTab: name => selectTab(name),
    get currentTab() { return currentTab; },
    relabel(root = document) {
      const elements = [...root.querySelectorAll("[data-i18n]")];
      if (root.matches?.("[data-i18n]")) elements.unshift(root);
      for (const element of elements) {
        element.textContent = this.t(element.dataset.i18n).replace(/\{(\w+)\}/g,
          (match, key) => element.dataset[key] ?? match);
      }
    },
  };
  function showError(error) {
    App.showResult("error", App.t("run_result"), String(error?.message ?? error));
  }
  // The notice changes the List panel height, which its width-only observers miss: Stop could be clipped.
  function refit() { window.fitZoom?.(document.getElementById("list-tab")); }
  function clearNotice() {
    const notice = document.getElementById("run-notice");
    if (!notice) return;
    notice.hidden = true;
    document.getElementById("run-notice-text").textContent = "";
    refit();
  }
  document.getElementById("run-notice-close")?.addEventListener("click", clearNotice);
  window.addEventListener("error", event => {
    if (event.message && !event.message.startsWith("ResizeObserver loop")) showError(event.error ?? event.message);
  });
  document.getElementById("result-dialog").addEventListener("close", () => {
    // Drain until a modal opens: messages routed to the notice fire no further close event.
    const dialog = document.getElementById("result-dialog");
    while (results.length && !dialog.open) App.showResult(...results.shift());
  });
  window.addEventListener("unhandledrejection", event => {
    event.preventDefault();
    showError(event.reason);
  });
  // A pane's enter() may refuse (returns false): the previous tab stays shown.
  async function selectTab(name) {
    if (switching || !panes.has(name)) return false;
    if (name === "list" && App.kind === "E36441A") return false;
    switching = true;
    try {
      if (name !== currentTab) {
        if (panes.get(name).enter && !(await panes.get(name).enter())) return false;
        await panes.get(currentTab).leave?.();
      }
      currentTab = name;
      for (const tab of panes.keys()) {
        document.getElementById(`${tab}-tab`).hidden = tab !== name;
        document.getElementById(`tab-${tab}`).setAttribute("aria-selected", String(tab === name));
      }
      return true;
    } finally {
      switching = false;
    }
  }
  function busyButtons() {
    document.querySelectorAll("#btn-off, [data-action='run']")
      .forEach(button => { button.disabled = !App.powerAllowed; });
    document.getElementById("btn-scan").disabled = !App.powerAllowed;
    document.getElementById("btn-test").disabled = !App.powerAllowed;
    for (const id of ["res-0", "res-1", "pick-0", "pick-1", "chk-demo"]) document.getElementById(id).disabled = App.state === "analysis";
  }
  function dispatch(type, ...args) {
    if (type === "state") {
      const p = args[0];
      if (p.seq <= App.stateSeq) return; // late event from an interleaved poll: drop, do not emit
      if (p.state === "power" && App.state !== "power") {
        clearNotice();
        const dialog = document.getElementById("result-dialog");
        if (dialog.open) dialog.close();
      }
      App.stateSeq = p.seq; App.state = p.state; App.gen = p.gen;
      App.busy = BUSY_STATES.includes(p.state);
      App.powerAllowed = p.state === "idle";
      busyButtons();
    } else if (type === "busy") {
      if (App.stateSeq < 0) { App.busy = args[0]; App.powerAllowed = !args[0]; busyButtons(); }
    } else if (type === "kind") {
      App.kind = args[0];
      document.getElementById("tab-list").disabled = !LIST_VERIFIED || App.kind === "E36441A";
      if (App.kind === "E36441A") selectTab("seq");
    } else if (type === "result") {
      App.showResult(...args);
    }
    emit(type, ...args);
  }
  let pollFailures = 0; // consecutive failed polls: sets the backoff and reports only the first
  async function poll() {
    try {
      for (const event of await App.api.poll()) {
        try { dispatch(...event); } catch (error) { showError(error); }
      }
      pollFailures = 0;
    } catch (error) {
      if (!pollFailures++) showError(error);
    }
    window.setTimeout(poll, Math.min(5000, 100 * 2 ** Math.max(0, pollFailures - 1)));
  }
  document.getElementById("tab-seq").addEventListener("click", () => selectTab("seq"));
  document.getElementById("tab-list").addEventListener("click", () => selectTab("list"));
  document.getElementById("btn-lang").addEventListener("click", async () => {
    if (!App.api) return;
    await App.api.set_lang(App.lang === "zh" ? "en" : "zh");
    App.lang = (await App.api.strings()).lang;
    document.documentElement.lang = App.lang === "en" ? "en" : "zh-Hant";
    document.title = App.t("title");
    App.relabel();
    for (const tab of tabs) tab.relabel();
    emit("lang");
  });
  function applyTheme(theme) {
    App.theme = theme;
    (document.documentElement.dataset ||= {}).theme = theme;
    const button = document.getElementById("btn-theme");
    if (button) button.dataset.i18n = theme === "dark" ? "theme_light" : "theme_dark";
    App.relabel();
    emit("theme", theme);
  }
  let changingTheme = false;
  document.getElementById("btn-theme")?.addEventListener("click", async () => {
    if (!ready || changingTheme) return;
    changingTheme = true;
    try {
      const next = App.theme === "dark" ? "light" : "dark";
      await App.api.set_theme(next);
      App.config.theme = next;
      applyTheme(next);
    } catch (error) {
      showError(error);  // the theme stays as it was; tell the user why
    } finally {
      changingTheme = false;
    }
  });
  window.addEventListener("pywebviewready", async () => {
    App.api = window.pywebview.api;
    // Before poll(): an E36441A "kind" event must be able to lock the tab again.
    document.getElementById("tab-list").disabled = !LIST_VERIFIED;
    poll();
    try {
      const translated = await App.api.strings();
      const config = App.config = await App.api.config();
      strings = translated.strings;
      App.lang = translated.lang;
      document.documentElement.lang = App.lang === "en" ? "en" : "zh-Hant";
      document.title = App.t("title");
      for (let i = 0; i < 2; i++) document.getElementById(`res-${i}`).value = config.resources[i] ?? "";
      document.getElementById("chk-demo").checked = config.demo;
      applyTheme(config.theme === "light" || config.theme === "dark" ? config.theme
        : window.matchMedia?.("(prefers-color-scheme: dark)").matches ? "dark" : "light");
      ready = true;
      for (const tab of tabs) await tab.init();
      emit("ready");
      if (config.selftest_mode === true && App.selftest) await App.selftest();
      await App.api.selftest_report(true, "");
    } catch (error) {
      await App.api.selftest_report(false, String(error?.message ?? error));
      showError(error);
    }
  });
})();
