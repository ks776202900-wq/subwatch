document.querySelectorAll("form[data-confirm]").forEach(f =>
  f.addEventListener("submit", e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
document.querySelectorAll(".flash").forEach(el => setTimeout(() => el.remove(), 6000));

// Collapsible desktop sidebar & mobile drawer
const appShell = document.getElementById("appShell");
const sidebarToggle = document.getElementById("sidebarToggle");
const mobileSidebarBtn = document.getElementById("mobileSidebarBtn");
const sidebarBackdrop = document.getElementById("sidebarBackdrop");

if (appShell) {
  if (localStorage.getItem("sw_sidebar_collapsed") === "1") {
    appShell.classList.add("collapsed");
  }
  if (sidebarToggle) {
    sidebarToggle.addEventListener("click", () => {
      appShell.classList.toggle("collapsed");
      localStorage.setItem("sw_sidebar_collapsed", appShell.classList.contains("collapsed") ? "1" : "0");
    });
  }
  const setMobileSidebar = open => {
    appShell.classList.toggle("mobile-open", open);
    if (sidebarBackdrop) sidebarBackdrop.hidden = !open;
  };
  if (mobileSidebarBtn) {
    mobileSidebarBtn.addEventListener("click", () => setMobileSidebar(!appShell.classList.contains("mobile-open")));
  }
  if (sidebarBackdrop) {
    sidebarBackdrop.addEventListener("click", () => setMobileSidebar(false));
  }
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && appShell.classList.contains("mobile-open")) setMobileSidebar(false);
  });
}

// Notification Center dropdown
const notifBtn = document.getElementById("notifBtn");
const notifPanel = document.getElementById("notifPanel");
const notifList = document.getElementById("notifList");
if (notifBtn && notifPanel) {
  const closeNotif = () => {
    notifPanel.hidden = true;
    notifBtn.setAttribute("aria-expanded", "false");
  };
  const loadNotifs = async () => {
    if (!notifList) return;
    try {
      const res = await fetch("/api/notifications");
      const data = await res.json();
      if (!data.items || !data.items.length) {
        notifList.innerHTML = '<div class="notif-empty">All caught up! No urgent alerts right now.</div>';
        return;
      }
      notifList.innerHTML = "";
      data.items.forEach(it => {
        const a = document.createElement("a");
        a.className = "notif-item";
        a.href = "/notifications";
        const b = document.createElement("span");
        b.className = `badge ${it.kind}`;
        b.textContent = it.badge;
        const box = document.createElement("div");
        const st = document.createElement("strong");
        st.textContent = it.name;
        const sm = document.createElement("small");
        sm.textContent = it.detail;
        box.append(st, sm);
        a.append(b, box);
        notifList.appendChild(a);
      });
    } catch {
      notifList.innerHTML = '<div class="notif-empty">Could not load notifications.</div>';
    }
  };
  notifBtn.addEventListener("click", e => {
    e.stopPropagation();
    const open = notifPanel.hidden;
    notifPanel.hidden = !open;
    notifBtn.setAttribute("aria-expanded", String(open));
    if (open) loadNotifs();
  });
  document.addEventListener("click", e => {
    if (!notifPanel.hidden && !notifPanel.contains(e.target) && !notifBtn.contains(e.target)) closeNotif();
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !notifPanel.hidden) closeNotif();
  });
}

// Zuno AI Navigator
const zunoToggle = document.getElementById("zunoToggle");
const zunoDrawer = document.getElementById("zunoDrawer");
const zunoClose = document.getElementById("zunoClose");
const zunoForm = document.getElementById("zunoForm");
const zunoInput = document.getElementById("zunoInput");
const zunoMessages = document.getElementById("zunoMessages");

if (zunoToggle && zunoDrawer) {
  const setZunoOpen = open => {
    zunoDrawer.hidden = !open;
    zunoToggle.setAttribute("aria-expanded", String(open));
    if (open && zunoInput) zunoInput.focus();
  };
  zunoToggle.addEventListener("click", () => setZunoOpen(zunoDrawer.hidden));
  if (zunoClose) zunoClose.addEventListener("click", () => setZunoOpen(false));

  const appendMsg = (text, who, steps = [], actions = []) => {
    const div = document.createElement("div");
    div.className = `zuno-msg ${who}`;
    const p = document.createElement("p");
    p.textContent = text;
    div.appendChild(p);
    if (steps && steps.length) {
      const ol = document.createElement("ol");
      ol.className = "zuno-steps";
      steps.forEach(s => {
        const li = document.createElement("li");
        li.textContent = s;
        ol.appendChild(li);
      });
      div.appendChild(ol);
    }
    if (actions && actions.length) {
      const bar = document.createElement("div");
      bar.className = "zuno-actions";
      actions.forEach(a => {
        const link = document.createElement("a");
        link.className = "btn small";
        link.href = a.url;
        link.textContent = a.label;
        bar.appendChild(link);
      });
      div.appendChild(bar);
    }
    zunoMessages.appendChild(div);
    zunoMessages.scrollTop = zunoMessages.scrollHeight;
  };

  const askZuno = async query => {
    const q = query.trim();
    if (!q) return;
    appendMsg(q, "user");
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
    try {
      const res = await fetch("/api/navigator", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ query: q })
      });
      const data = await res.json();
      appendMsg(data.message, "bot", data.steps, data.actions);
    } catch {
      appendMsg("Oops, I had trouble connecting. Try clicking one of the links in the sidebar!", "bot");
    }
  };

  if (zunoForm) {
    zunoForm.addEventListener("submit", e => {
      e.preventDefault();
      const q = zunoInput.value;
      zunoInput.value = "";
      askZuno(q);
    });
  }
  document.querySelectorAll("[data-zuno-q]").forEach(chip => {
    chip.addEventListener("click", () => askZuno(chip.dataset.zunoQ));
  });
}

// Subscriptions page: inline category + dialog + trial/alerts toggle
const toggleAddCat = document.getElementById("toggleAddCat");
const quickAddCat = document.getElementById("quickAddCat");
if (toggleAddCat && quickAddCat) {
  toggleAddCat.addEventListener("click", () => {
    const open = quickAddCat.hidden;
    quickAddCat.hidden = !open;
    toggleAddCat.setAttribute("aria-expanded", String(open));
    if (open) quickAddCat.querySelector("input")?.focus();
  });
}

const toggleMoreFields = document.getElementById("toggleMoreFields");
const moreFields = document.getElementById("moreFields");
if (toggleMoreFields && moreFields) {
  toggleMoreFields.addEventListener("click", () => {
    const open = moreFields.hidden;
    moreFields.hidden = !open;
    toggleMoreFields.setAttribute("aria-expanded", String(open));
    toggleMoreFields.textContent = open ? "Hide trial & alerts ▴" : "Trial, alerts & logo ▾";
  });
}

const subModal = document.getElementById("subModal");
const openSubModal = document.getElementById("openSubModal");
const closeSubModal = document.getElementById("closeSubModal");
if (subModal && openSubModal) {
  openSubModal.addEventListener("click", () => subModal.showModal());
  if (closeSubModal) closeSubModal.addEventListener("click", () => subModal.close());
  subModal.addEventListener("click", e => {
    if (e.target === subModal) subModal.close();
  });
}
