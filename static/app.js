(function () {
  "use strict";

  const state = {
    authenticated: false,
    username: null,
    currentYear: null,
    yearInfo: null,
    years: [],
    categories: [],
    centers: [],
    students: [],
    exams: [],
    summary: {},
    activeTab: "tab-forms",
    activeSubTab: "form-sub-centers",
    activeViewTable: "exam_results",
    selectionData: {
      exam: null,
      registered: [],
      eligible: [],
      override_candidates: [],
      unconfirmed_qualifiers: [],
    },
    resultsData: {
      exam: null,
      results: [],
      summary: {},
    },
    mainTabulator: null,
    auditTabulator: null,
  };

  // ===================================================================
  // Utility & API Helpers
  // ===================================================================

  function escapeHtml(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const el = document.createElement("div");
    el.className = `toast toast-${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3600);
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign(
      { "Content-Type": "application/json" },
      options.headers || {}
    );
    if (state.currentYear) {
      headers["X-Contest-Year"] = state.currentYear;
    }
    const resp = await fetch(path, Object.assign({}, options, { headers }));
    let data = null;
    const contentType = resp.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      data = await resp.json();
    }
    if (!resp.ok) {
      if (resp.status === 401 && !path.includes("/api/auth/login")) {
        showLoginScreen();
      }
      const errMsg = (data && data.error) || `Request failed (${resp.status})`;
      throw new Error(errMsg);
    }
    return data;
  }

  function buildExportUrl(basePath, params) {
    const url = new URL(basePath, window.location.origin);
    if (state.currentYear) {
      url.searchParams.set("year", state.currentYear);
    }
    Object.entries(params || {}).forEach(([k, v]) => {
      if (v !== undefined && v !== null && String(v).trim() !== "") {
        url.searchParams.set(k, String(v).trim());
      }
    });
    return url.toString();
  }

  // ===================================================================
  // Auth & Bootstrap Lifecycle
  // ===================================================================

  function showLoginScreen() {
    state.authenticated = false;
    document.getElementById("login-view").classList.remove("hidden");
    document.getElementById("app-view").classList.add("hidden");
  }

  function showAppScreen() {
    state.authenticated = true;
    document.getElementById("login-view").classList.add("hidden");
    document.getElementById("app-view").classList.remove("hidden");
  }

  async function checkSessionAndInit() {
    try {
      const me = await apiFetch("/api/auth/me");
      if (!me.authenticated) {
        showLoginScreen();
        return;
      }
      state.username = me.username;
      state.currentYear = me.current_year;
      state.years = me.years || [];
      showAppScreen();
      await loadBootstrap();
    } catch (err) {
      showLoginScreen();
    }
  }

  async function loadBootstrap() {
    try {
      const data = await apiFetch("/api/bootstrap");
      state.yearInfo = data.year;
      state.currentYear = data.year.label;
      state.categories = data.categories || [];
      state.centers = data.centers || [];
      state.students = data.students || [];
      state.exams = data.exams || [];
      state.summary = data.summary || {};

      await refreshYearsListQuiet();
      renderHeaderAndGlobalControls();
      renderCentersFormAndList();
      renderStudentsFormAndList();
      renderExamsFormAndList();
      populateExamSelectors();

      if (state.activeTab === "tab-selection") {
        await loadSelectionForSelectedExam();
      } else if (state.activeTab === "tab-results") {
        await loadResultsForSelectedExam();
      } else if (state.activeTab === "tab-views") {
        await loadTabulatorView();
      } else if (state.activeTab === "tab-admin") {
        await loadYearAdminAndAudit();
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function refreshYearsListQuiet() {
    try {
      const yData = await apiFetch("/api/years");
      state.years = yData.years || [];
    } catch (_) {
      // ignore
    }
  }

  function renderHeaderAndGlobalControls() {
    document.getElementById("current-user-label").textContent = state.username || "admin";
    document.getElementById("kpi-centers").textContent = state.summary.centers ?? 0;
    document.getElementById("kpi-students").textContent = state.summary.students ?? 0;
    document.getElementById("kpi-exams").textContent = state.summary.exams ?? 0;
    document.getElementById("kpi-regs").textContent = state.summary.exam_registrations ?? 0;
    document.getElementById("kpi-results").textContent = state.summary.exam_results ?? 0;

    const yearSelect = document.getElementById("global-year-select");
    yearSelect.innerHTML = state.years
      .map(
        (y) =>
          `<option value="${escapeHtml(y.label)}" ${
            y.label === state.currentYear ? "selected" : ""
          }>${escapeHtml(y.label)} (${y.status.toUpperCase()})</option>`
      )
      .join("");

    const isArchived = state.yearInfo && state.yearInfo.status === "archived";
    const statusBadge = document.getElementById("global-year-status");
    const archivedBanner = document.getElementById("archived-year-banner");

    if (isArchived) {
      statusBadge.textContent = "(ARCHIVED)";
      statusBadge.className = "";
      archivedBanner.classList.remove("hidden");
    } else {
      statusBadge.textContent = "(ACTIVE)";
      statusBadge.className = "";
      archivedBanner.classList.add("hidden");
    }
  }

  // ===================================================================
  // Tab 1A: Center Registration
  // ===================================================================

  function resetCenterForm() {
    document.getElementById("center-edit-mode").value = "create";
    document.getElementById("center-form-title").textContent = "Add Exam Center";
    document.getElementById("center-submit-btn").textContent = "Save Center";
    const codeInput = document.getElementById("center-code");
    codeInput.value = "";
    codeInput.disabled = false;
    document.getElementById("center-name").value = "";
    document.getElementById("center-notes").value = "";
  }

  function renderCentersFormAndList() {
    const q = (document.getElementById("center-list-filter").value || "").trim().toLowerCase();
    const tbody = document.getElementById("centers-tbody");

    const stuByCenter = {};
    state.students.forEach((s) => {
      stuByCenter[s.registered_center_code] = (stuByCenter[s.registered_center_code] || 0) + 1;
    });

    const filtered = state.centers.filter((c) => {
      if (!q) return true;
      return `${c.center_code} ${c.center_name} ${c.notes}`.toLowerCase().includes(q);
    });

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="6" style="text-align:center;color:var(--text-muted);padding:18px;">No exam centers registered yet. Add one on the left.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((c) => {
        const stuCount = stuByCenter[c.center_code] || 0;
        return `
          <tr>
            <td><strong>${escapeHtml(c.center_code)}</strong></td>
            <td>${escapeHtml(c.center_name)}</td>
            <td>${escapeHtml(c.notes || "—")}</td>
            <td><span class="badge badge-primary">${stuCount}</span></td>
            <td><span class="badge badge-neutral">${c.exam_sittings_count ?? "—"}</span></td>
            <td>
              <div class="btn-row">
                <button type="button" class="btn btn-secondary btn-sm" data-edit-center="${escapeHtml(c.center_code)}">Edit</button>
                <button type="button" class="btn btn-danger btn-sm" data-del-center="${escapeHtml(c.center_code)}">Delete</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  // ===================================================================
  // Tab 1B: Student Registration
  // ===================================================================

  function resetStudentForm() {
    document.getElementById("student-edit-mode").value = "create";
    document.getElementById("student-form-title").textContent = "Register Student";
    document.getElementById("student-submit-btn").textContent = "Save Student";
    const codeInput = document.getElementById("student-code");
    codeInput.value = "";
    codeInput.disabled = false;
    document.getElementById("student-name").value = "";
    document.getElementById("student-id-card").value = "";
    document.getElementById("student-dob").value = "";
  }

  function renderStudentsFormAndList() {
    const catSelect = document.getElementById("student-category");
    const curCat = catSelect.value;
    catSelect.innerHTML = state.categories
      .map((c) => `<option value="${escapeHtml(c.code)}">${escapeHtml(c.name)} (${escapeHtml(c.code)})</option>`)
      .join("");
    if (curCat && state.categories.some((c) => c.code === curCat)) {
      catSelect.value = curCat;
    }

    const centerSelect = document.getElementById("student-center");
    const curCenter = centerSelect.value;
    if (!state.centers.length) {
      centerSelect.innerHTML = `<option value="">-- Create a Center first --</option>`;
    } else {
      centerSelect.innerHTML = state.centers
        .map(
          (c) =>
            `<option value="${escapeHtml(c.center_code)}">${escapeHtml(c.center_code)} — ${escapeHtml(
              c.center_name
            )}</option>`
        )
        .join("");
      if (curCenter && state.centers.some((c) => c.center_code === curCenter)) {
        centerSelect.value = curCenter;
      }
    }

    const listCatFilter = document.getElementById("student-list-cat-filter");
    const prevFilterCat = listCatFilter.value;
    listCatFilter.innerHTML =
      `<option value="">All Categories</option>` +
      state.categories
        .map((c) => `<option value="${escapeHtml(c.code)}">${escapeHtml(c.name)}</option>`)
        .join("");
    listCatFilter.value = prevFilterCat;

    const listCenterFilter = document.getElementById("student-list-center-filter");
    const prevFilterCenter = listCenterFilter.value;
    listCenterFilter.innerHTML =
      `<option value="">All Centers</option>` +
      state.centers
        .map(
          (c) =>
            `<option value="${escapeHtml(c.center_code)}">${escapeHtml(c.center_code)} (${escapeHtml(
              c.center_name
            )})</option>`
        )
        .join("");
    listCenterFilter.value = prevFilterCenter;

    renderStudentsTableOnly();
  }

  function renderStudentsTableOnly() {
    const catFilter = document.getElementById("student-list-cat-filter").value;
    const centerFilter = document.getElementById("student-list-center-filter").value;
    const q = (document.getElementById("student-list-search").value || "").trim().toLowerCase();
    const tbody = document.getElementById("students-tbody");

    const filtered = state.students.filter((s) => {
      if (catFilter && s.category_code !== catFilter) return false;
      if (centerFilter && s.registered_center_code !== centerFilter) return false;
      if (q) {
        const hay = `${s.student_code} ${s.student_name} ${s.id_card} ${s.registered_center_code}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text-muted);padding:18px;">No matching students found.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map(
        (s) => `
        <tr>
          <td><strong>${escapeHtml(s.student_code)}</strong></td>
          <td>${escapeHtml(s.student_name)}</td>
          <td><span class="badge badge-primary">${escapeHtml(s.category_name || s.category_code)}</span></td>
          <td>${escapeHtml(s.registered_center_code)} <span style="color:var(--text-muted);font-size:12px;">(${escapeHtml(s.registered_center_name)})</span></td>
          <td>${escapeHtml(s.id_card || "—")}</td>
          <td>${escapeHtml(s.dob || "—")}</td>
          <td>
            <div class="btn-row">
              <button type="button" class="btn btn-secondary btn-sm" data-edit-student="${escapeHtml(s.student_code)}">Edit</button>
              <button type="button" class="btn btn-danger btn-sm" data-del-student="${escapeHtml(s.student_code)}">Delete</button>
            </div>
          </td>
        </tr>
      `
      )
      .join("");
  }

  // ===================================================================
  // Tab 1C: Exam Metadata
  // ===================================================================

  function resetExamForm() {
    document.getElementById("exam-edit-mode").value = "create";
    document.getElementById("exam-form-title").textContent = "Define Contest Exam";
    document.getElementById("exam-submit-btn").textContent = "Save Exam Metadata";
    const codeInput = document.getElementById("exam-code");
    codeInput.value = "";
    codeInput.disabled = false;
    document.getElementById("exam-name").value = "";
    document.getElementById("exam-date").value = "";
    document.getElementById("exam-end-date").value = "";
    document.getElementById("exam-max-mark").value = "100";
    document.getElementById("exam-cutoff-mark").value = "";
    document.getElementById("exam-pass-operator").value = ">=";
    renderExamCheckboxes([], []);
  }

  function renderExamCheckboxes(selectedCategories = [], selectedQualifiers = [], editingExamCode = "") {
    const catBox = document.getElementById("exam-categories-box");
    catBox.innerHTML = state.categories
      .map((c) => {
        const checked = selectedCategories.includes(c.code) ? "checked" : "";
        return `
          <label class="checkbox-chip">
            <input type="checkbox" name="exam-cat-cb" value="${escapeHtml(c.code)}" ${checked} />
            ${escapeHtml(c.name)} (${escapeHtml(c.code)})
          </label>
        `;
      })
      .join("");

    const qualBox = document.getElementById("exam-qualifiers-box");
    const candidateExams = state.exams.filter((e) => e.exam_code !== editingExamCode);
    if (!candidateExams.length) {
      qualBox.innerHTML = `<span style="color:var(--text-muted);font-size:12px;">No other exams exist yet (Round 1 exams have no qualifiers).</span>`;
    } else {
      qualBox.innerHTML = candidateExams
        .map((e) => {
          const checked = selectedQualifiers.includes(e.exam_code) ? "checked" : "";
          return `
            <label class="checkbox-chip">
              <input type="checkbox" name="exam-qual-cb" value="${escapeHtml(e.exam_code)}" ${checked} />
              ${escapeHtml(e.exam_code)} (${escapeHtml(e.exam_name)})
            </label>
          `;
        })
        .join("");
    }
  }

  function renderExamsFormAndList() {
    const editMode = document.getElementById("exam-edit-mode").value;
    if (editMode === "create") {
      const curCats = Array.from(document.querySelectorAll('input[name="exam-cat-cb"]:checked')).map(
        (el) => el.value
      );
      const curQuals = Array.from(document.querySelectorAll('input[name="exam-qual-cb"]:checked')).map(
        (el) => el.value
      );
      renderExamCheckboxes(curCats, curQuals, "");
    }

    const tbody = document.getElementById("exams-tbody");
    if (!state.exams.length) {
      tbody.innerHTML = `<tr><td colspan="9" style="text-align:center;color:var(--text-muted);padding:18px;">No exams created for this year yet. Define one on the left.</td></tr>`;
      return;
    }

    tbody.innerHTML = state.exams
      .map((ex) => {
        const catsHtml = escapeHtml((ex.categories || []).join(", "));
        const qualsHtml =
          ex.qualifiers && ex.qualifiers.length
            ? escapeHtml(ex.qualifiers.join(", "))
            : "None (Round 1)";

        const dateStr = ex.exam_date
          ? ex.exam_end_date && ex.exam_end_date !== ex.exam_date
            ? `${ex.exam_date} to ${ex.exam_end_date}`
            : ex.exam_date
          : "—";

        const cutoffStr =
          ex.cutoff_mark !== null && ex.cutoff_mark !== undefined
            ? `${ex.pass_operator || ">="} ${ex.cutoff_mark}`
            : "Not set";

        let statusBadge = "Open";
        if (ex.is_locked && ex.pass_confirmed) {
          statusBadge = `Confirmed & Locked (${ex.pass_count}P / ${ex.fail_count}F)`;
        } else if (ex.ready_to_confirm) {
          statusBadge = "Ready to Confirm";
        }

        return `
          <tr>
            <td><strong>${escapeHtml(ex.exam_code)}</strong></td>
            <td>${escapeHtml(ex.exam_name)}</td>
            <td>${catsHtml}</td>
            <td>${qualsHtml}</td>
            <td>${dateStr}</td>
            <td>Max: ${ex.max_mark} | Cutoff: ${escapeHtml(cutoffStr)}</td>
            <td>Regs: ${ex.registered_count} | Scored: ${ex.scored_count}/${ex.registered_count}</td>
            <td>${statusBadge}</td>
            <td>
              <div class="btn-row">
                <button type="button" class="btn btn-secondary btn-sm" data-edit-exam="${escapeHtml(ex.exam_code)}" ${
                  ex.is_locked ? "disabled title='Unlock exam in Enter Results tab first'" : ""
                }>Edit</button>
                <button type="button" class="btn btn-secondary btn-sm" data-goto-select="${escapeHtml(ex.exam_code)}">Selection</button>
                <button type="button" class="btn btn-secondary btn-sm" data-goto-results="${escapeHtml(ex.exam_code)}">Scores</button>
                <button type="button" class="btn btn-danger btn-sm" data-del-exam="${escapeHtml(ex.exam_code)}" ${
                  ex.is_locked ? "disabled" : ""
                }>Delete</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function populateExamSelectors() {
    const examOptionsHtml = state.exams.length
      ? state.exams
          .map(
            (e) =>
              `<option value="${escapeHtml(e.exam_code)}">${escapeHtml(e.exam_code)} — ${escapeHtml(
                e.exam_name
              )} [${(e.categories || []).join("+")}]</option>`
          )
          .join("")
      : `<option value="">-- Create an Exam in Form Tab first --</option>`;

    const selExam = document.getElementById("sel-exam-select");
    const prevSelExam = selExam.value;
    selExam.innerHTML = examOptionsHtml;
    if (prevSelExam && state.exams.some((e) => e.exam_code === prevSelExam)) {
      selExam.value = prevSelExam;
    }

    const resExam = document.getElementById("res-exam-select");
    const prevResExam = resExam.value;
    resExam.innerHTML = examOptionsHtml;
    if (prevResExam && state.exams.some((e) => e.exam_code === prevResExam)) {
      resExam.value = prevResExam;
    }

    const viewExam = document.getElementById("view-exam-filter");
    const prevViewExam = viewExam.value;
    viewExam.innerHTML =
      `<option value="">All Exams</option>` +
      state.exams
        .map(
          (e) => `<option value="${escapeHtml(e.exam_code)}">${escapeHtml(e.exam_code)} (${escapeHtml(e.exam_name)})</option>`
        )
        .join("");
    viewExam.value = prevViewExam;

    const catOptions =
      `<option value="">All Categories</option>` +
      state.categories
        .map((c) => `<option value="${escapeHtml(c.code)}">${escapeHtml(c.name)}</option>`)
        .join("");

    const selCatFilter = document.getElementById("sel-category-filter");
    const prevSelCat = selCatFilter.value;
    selCatFilter.innerHTML = catOptions;
    selCatFilter.value = prevSelCat;

    const viewCatFilter = document.getElementById("view-category-filter");
    const prevViewCat = viewCatFilter.value;
    viewCatFilter.innerHTML = catOptions;
    viewCatFilter.value = prevViewCat;

    const centerOptionsHtml = state.centers
      .map(
        (c) =>
          `<option value="${escapeHtml(c.center_code)}">${escapeHtml(c.center_code)} — ${escapeHtml(
            c.center_name
          )}</option>`
      )
      .join("");

    document.getElementById("sel-default-center").innerHTML =
      `<option value="">Use Student's Registered Center</option>` + centerOptionsHtml;
    document.getElementById("sel-reg-center-filter").innerHTML =
      `<option value="">All Sitting Centers</option>` + centerOptionsHtml;
    document.getElementById("res-center-filter").innerHTML =
      `<option value="">All Sitting Centers</option>` + centerOptionsHtml;
    document.getElementById("view-center-filter").innerHTML =
      `<option value="">All Centers / Schools</option>` + centerOptionsHtml;
  }

  // ===================================================================
  // Tab 2: Exam Selection & Exam Registration
  // ===================================================================

  async function loadSelectionForSelectedExam() {
    const examCode = document.getElementById("sel-exam-select").value;
    const strip = document.getElementById("sel-exam-meta-strip");
    const warn = document.getElementById("sel-unconfirmed-warning");

    if (!examCode) {
      strip.innerHTML = `<div class="status-strip-item">Select or create an exam to manage student exam registrations.</div>`;
      warn.classList.add("hidden");
      document.getElementById("sel-eligible-tbody").innerHTML = "";
      document.getElementById("sel-override-tbody").innerHTML = "";
      document.getElementById("sel-registered-tbody").innerHTML = "";
      document.getElementById("sel-registered-count").textContent = "0";
      return;
    }

    try {
      const data = await apiFetch(`/api/exams/${encodeURIComponent(examCode)}/selection`);
      state.selectionData = data;
      renderSelectionTables();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function buildSittingCenterSelectHtml(selectedCenterCode, extraClass, studentCode, disabled = false) {
    return `
      <select class="${extraClass}" data-student-center="${escapeHtml(studentCode)}" style="min-width:155px;" ${
      disabled ? "disabled" : ""
    }>
        ${state.centers
          .map(
            (c) =>
              `<option value="${escapeHtml(c.center_code)}" ${
                c.center_code === selectedCenterCode ? "selected" : ""
              }>${escapeHtml(c.center_code)} (${escapeHtml(c.center_name)})</option>`
          )
          .join("")}
      </select>
    `;
  }

  function renderSelectionTables() {
    const { exam, registered, eligible, override_candidates, unconfirmed_qualifiers } =
      state.selectionData;
    if (!exam) return;

    const strip = document.getElementById("sel-exam-meta-strip");
    const qualsText =
      exam.qualifiers && exam.qualifiers.length
        ? exam.qualifiers.join(" + ")
        : "None (First-Round Category Pool)";

    strip.innerHTML = `
      <div class="status-strip-item"><span>Exam:</span> <strong>${escapeHtml(exam.exam_code)} (${escapeHtml(exam.exam_name)})</strong></div>
      <div class="status-strip-item"><span>Target Categories:</span> <strong>${escapeHtml((exam.categories || []).join(", "))}</strong></div>
      <div class="status-strip-item"><span>Qualifier Feeders:</span> <strong>${escapeHtml(qualsText)}</strong></div>
      <div class="status-strip-item"><span>Eligible Beside:</span> <strong>${eligible.length}</strong></div>
      <div class="status-strip-item"><span>Registered:</span> <strong>${registered.length}</strong></div>
      <div class="status-strip-item"><span>Exam Status:</span> <strong>${exam.is_locked ? "LOCKED" : "OPEN"}</strong></div>
    `;

    const warn = document.getElementById("sel-unconfirmed-warning");
    if (unconfirmed_qualifiers && unconfirmed_qualifiers.length) {
      warn.textContent = `Notice: Qualifier exam(s) [${unconfirmed_qualifiers.join(
        ", "
      )}] have not had their Pass/Fail Cutoff confirmed yet. Confirm them in Tab 3 first so passing students appear in the Eligible Candidates list below.`;
      warn.classList.remove("hidden");
    } else {
      warn.classList.add("hidden");
    }

    const catFilter = document.getElementById("sel-category-filter").value;
    const defaultSittingCenter = document.getElementById("sel-default-center").value;
    const eligibleQ = (document.getElementById("sel-eligible-search").value || "").trim().toLowerCase();
    const overrideQ = (document.getElementById("sel-override-search").value || "").trim().toLowerCase();
    const regCenterFilter = document.getElementById("sel-reg-center-filter").value;
    const regQ = (document.getElementById("sel-registered-search").value || "").trim().toLowerCase();

    // 1. Eligible Candidates Table
    const filteredEligible = eligible.filter((s) => {
      if (catFilter && s.category_code !== catFilter) return false;
      if (eligibleQ) {
        const hay = `${s.student_code} ${s.student_name} ${s.registered_center_code} ${s.qualification_reason}`.toLowerCase();
        if (!hay.includes(eligibleQ)) return false;
      }
      return true;
    });

    const elTbody = document.getElementById("sel-eligible-tbody");
    if (!filteredEligible.length) {
      elTbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:16px;">No remaining eligible candidates match this filter.</td></tr>`;
    } else {
      elTbody.innerHTML = filteredEligible
        .map((s) => {
          const sitCenter = defaultSittingCenter || s.registered_center_code;
          return `
            <tr>
              <td>
                <strong>${escapeHtml(s.student_code)}</strong><br/>
                <span>${escapeHtml(s.student_name)}</span>
              </td>
              <td><span class="badge badge-primary">${escapeHtml(s.category_code)}</span></td>
              <td><span class="badge badge-success">${escapeHtml(s.qualification_reason || "Qualified")}</span></td>
              <td>${buildSittingCenterSelectHtml(sitCenter, "eligible-center-select", s.student_code, exam.is_locked)}</td>
              <td>
                <button type="button" class="btn btn-primary btn-sm" data-select-eligible="${escapeHtml(s.student_code)}" ${
                  exam.is_locked ? "disabled" : ""
                }>Select &rarr;</button>
              </td>
            </tr>
          `;
        })
        .join("");
    }

    // 2. Override Pool Table
    const filteredOverride = override_candidates.filter((s) => {
      if (catFilter && s.category_code !== catFilter) return false;
      if (overrideQ) {
        const hay = `${s.student_code} ${s.student_name} ${s.qualification_reason}`.toLowerCase();
        if (!hay.includes(overrideQ)) return false;
      }
      return true;
    });

    const ovTbody = document.getElementById("sel-override-tbody");
    if (!filteredOverride.length) {
      ovTbody.innerHTML = `<tr><td colspan="5" style="text-align:center;color:var(--text-muted);padding:14px;">No non-passer override candidates found.</td></tr>`;
    } else {
      ovTbody.innerHTML = filteredOverride
        .map((s) => {
          const sitCenter = defaultSittingCenter || s.registered_center_code;
          return `
            <tr>
              <td>
                <strong>${escapeHtml(s.student_code)}</strong><br/>
                <span>${escapeHtml(s.student_name)}</span>
              </td>
              <td><span class="badge badge-neutral">${escapeHtml(s.category_code)}</span></td>
              <td><span class="badge badge-warning">${escapeHtml(s.qualification_reason)}</span></td>
              <td>${buildSittingCenterSelectHtml(sitCenter, "override-center-select", s.student_code, exam.is_locked)}</td>
              <td>
                <button type="button" class="btn btn-warning btn-sm" data-select-override="${escapeHtml(s.student_code)}" ${
                  exam.is_locked ? "disabled" : ""
                }>Override &rarr;</button>
              </td>
            </tr>
          `;
        })
        .join("");
    }

    // 3. Registered Students Table
    document.getElementById("sel-registered-count").textContent = String(registered.length);
    const filteredReg = registered.filter((r) => {
      if (catFilter && r.category_code !== catFilter) return false;
      if (regCenterFilter && r.sitting_center_code !== regCenterFilter) return false;
      if (regQ) {
        const hay = `${r.student_code} ${r.student_name} ${r.sitting_center_code} ${r.registered_center_code}`.toLowerCase();
        if (!hay.includes(regQ)) return false;
      }
      return true;
    });

    const regTbody = document.getElementById("sel-registered-tbody");
    if (!filteredReg.length) {
      regTbody.innerHTML = `<tr><td colspan="7" style="text-align:center;color:var(--text-muted);padding:18px;">No students registered for this exam yet. Select candidates from the left pane.</td></tr>`;
    } else {
      regTbody.innerHTML = filteredReg
        .map((r) => {
          const typeBadge =
            r.selection_type === "override"
              ? `<span class="badge badge-warning">override</span>`
              : `<span class="badge badge-success">qualified</span>`;
          return `
            <tr>
              <td><strong>${escapeHtml(r.student_code)}</strong></td>
              <td>${escapeHtml(r.student_name)}</td>
              <td><span class="badge badge-primary">${escapeHtml(r.category_code)}</span></td>
              <td>${escapeHtml(r.registered_center_code)}</td>
              <td>${buildSittingCenterSelectHtml(r.sitting_center_code, "reg-inline-center-select", r.student_code, exam.is_locked)}</td>
              <td>${typeBadge}</td>
              <td>
                <button type="button" class="btn btn-danger btn-sm" data-remove-reg="${escapeHtml(r.student_code)}" ${
                  exam.is_locked ? "disabled" : ""
                }>Remove</button>
              </td>
            </tr>
          `;
        })
        .join("");
    }
  }

  // ===================================================================
  // Tab 3: Enter Results & Pass/Fail Confirmation Form
  // ===================================================================

  async function loadResultsForSelectedExam() {
    const examCode = document.getElementById("res-exam-select").value;
    const strip = document.getElementById("res-status-strip");
    if (!examCode) {
      strip.innerHTML = `<div class="status-strip-item">Select an exam above to enter scores and confirm pass/fail.</div>`;
      document.getElementById("res-scores-tbody").innerHTML = "";
      return;
    }

    try {
      const data = await apiFetch(`/api/exams/${encodeURIComponent(examCode)}/results`);
      state.resultsData = data;
      renderResultsAndConfirmation();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderResultsAndConfirmation() {
    const { exam, results, summary } = state.resultsData;
    if (!exam) return;

    const strip = document.getElementById("res-status-strip");
      strip.innerHTML = `
      <div class="status-strip-item"><span>Exam:</span> <strong>${escapeHtml(exam.exam_code)} — ${escapeHtml(exam.exam_name)}</strong></div>
      <div class="status-strip-item"><span>Registered:</span> <strong>${summary.total_registered}</strong></div>
      <div class="status-strip-item"><span>Scored:</span> <strong>${summary.total_scored}/${summary.total_registered}</strong></div>
      <div class="status-strip-item"><span>Missing:</span> <strong>${summary.missing_scores}</strong></div>
      <div class="status-strip-item"><span>Max:</span> <strong>${exam.max_mark}</strong></div>
      <div class="status-strip-item"><span>Cutoff:</span> <strong>${
        exam.cutoff_mark !== null && exam.cutoff_mark !== undefined
          ? `${exam.pass_operator || ">="} ${exam.cutoff_mark}`
          : "Not set"
      }</strong></div>
      <div class="status-strip-item"><span>Status:</span> <strong>${
        exam.is_locked ? "LOCKED" : "OPEN"
      }</strong></div>
    `;

    const unlockBtn = document.getElementById("res-unlock-btn");
    const saveAllBtn = document.getElementById("res-save-all-btn");
    if (exam.is_locked) {
      unlockBtn.classList.remove("hidden");
      saveAllBtn.disabled = true;
    } else {
      unlockBtn.classList.add("hidden");
      saveAllBtn.disabled = summary.total_registered === 0;
    }

    // Confirmation Form state
    const confirmBox = document.getElementById("confirm-form-box");
    const confirmBadge = document.getElementById("confirm-ready-badge");
    const confirmMsg = document.getElementById("confirm-status-message");
    const cutoffInput = document.getElementById("confirm-cutoff-input");
    const operatorSelect = document.getElementById("confirm-operator-select");
    const confirmSubmitBtn = document.getElementById("confirm-submit-btn");

    if (cutoffInput.dataset.boundExam !== exam.exam_code) {
      cutoffInput.value = exam.cutoff_mark !== null && exam.cutoff_mark !== undefined ? exam.cutoff_mark : "";
      operatorSelect.value = exam.pass_operator || ">=";
      cutoffInput.dataset.boundExam = exam.exam_code;
    }

    if (exam.is_locked && exam.pass_confirmed) {
      confirmBox.classList.add("disabled-box");
      confirmBadge.className = "badge badge-success";
      confirmBadge.textContent = "Confirmed & Locked";
      confirmMsg.textContent = `Pass/Fail confirmed (${exam.pass_operator} ${exam.cutoff_mark}): ${summary.pass_count} PASSED, ${summary.fail_count} FAILED. Unlock the exam above if you need to edit scores and re-confirm.`;
      cutoffInput.disabled = true;
      operatorSelect.disabled = true;
      confirmSubmitBtn.disabled = true;
    } else if (!summary.all_scores_entered) {
      confirmBox.classList.add("disabled-box");
      confirmBadge.className = "badge badge-warning";
      confirmBadge.textContent = "Awaiting All Scores";
      if (summary.total_registered === 0) {
        confirmMsg.textContent = "No students are registered for this exam yet. Go to Tab 2 (Exam Registration & Selection) first.";
      } else {
        confirmMsg.textContent = `Enter and save scores for the remaining ${summary.missing_scores} registered student(s) to unlock this Pass/Fail Confirmation form.`;
      }
      cutoffInput.disabled = true;
      operatorSelect.disabled = true;
      confirmSubmitBtn.disabled = true;
    } else {
      confirmBox.classList.remove("disabled-box");
      confirmBadge.className = "badge badge-primary";
      confirmBadge.textContent = "Ready to Confirm";
      confirmMsg.textContent = "All scores have been entered! Choose the cutoff mark and pass operator (>= or >) below to confirm Pass/Fail and lock this exam.";
      cutoffInput.disabled = false;
      operatorSelect.disabled = false;
      confirmSubmitBtn.disabled = false;
    }

    updateLivePassFailPreview();
    renderResultsTableOnly();
  }

  function updateLivePassFailPreview() {
    const results = state.resultsData.results || [];
    const cutoffVal = parseFloat(document.getElementById("confirm-cutoff-input").value);
    const op = document.getElementById("confirm-operator-select").value;
    let passCount = 0;
    let failCount = 0;

    if (!Number.isNaN(cutoffVal)) {
      results.forEach((r) => {
        const inputEl = document.querySelector(`input.score-input[data-score-student="${CSS.escape(r.student_code)}"]`);
        const rawVal = inputEl ? parseFloat(inputEl.value) : r.score;
        if (rawVal !== null && rawVal !== undefined && !Number.isNaN(rawVal)) {
          const passed = op === ">=" ? rawVal >= cutoffVal : rawVal > cutoffVal;
          if (passed) passCount++;
          else failCount++;
        }
      });
    }

    document.getElementById("preview-pass-count").textContent = String(passCount);
    document.getElementById("preview-fail-count").textContent = String(failCount);
  }

  function renderResultsTableOnly() {
    const { exam, results } = state.resultsData;
    if (!exam) return;

    const centerFilter = document.getElementById("res-center-filter").value;
    const q = (document.getElementById("res-search-input").value || "").trim().toLowerCase();
    const tbody = document.getElementById("res-scores-tbody");

    const filtered = (results || []).filter((r) => {
      if (centerFilter && r.sitting_center_code !== centerFilter) return false;
      if (q) {
        const hay = `${r.student_code} ${r.student_name} ${r.sitting_center_code}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    if (!filtered.length) {
      tbody.innerHTML = `<tr><td colspan="8" style="text-align:center;color:var(--text-muted);padding:18px;">No registered students match this filter.</td></tr>`;
      return;
    }

    tbody.innerHTML = filtered
      .map((r) => {
        let passBadge = `<span class="badge badge-neutral">Pending Confirm</span>`;
        if (r.is_pass === true) {
          passBadge = `<span class="badge badge-success">PASS</span>`;
        } else if (r.is_pass === false) {
          passBadge = `<span class="badge badge-danger">FAIL</span>`;
        }

        const scoreVal = r.score !== null && r.score !== undefined ? r.score : "";
        return `
          <tr>
            <td><strong>${escapeHtml(r.student_code)}</strong></td>
            <td>${escapeHtml(r.student_name)}</td>
            <td><span class="badge badge-primary">${escapeHtml(r.category_code)}</span></td>
            <td>${escapeHtml(r.sitting_center_code)} <span style="color:var(--text-muted);font-size:11.5px;">(${escapeHtml(r.sitting_center_name)})</span></td>
            <td>
              <input
                type="number"
                step="0.01"
                min="0"
                max="${exam.max_mark}"
                class="score-input"
                data-score-student="${escapeHtml(r.student_code)}"
                value="${escapeHtml(scoreVal)}"
                placeholder="0 - ${exam.max_mark}"
                ${exam.is_locked ? "disabled" : ""}
              />
            </td>
            <td>/ ${exam.max_mark}</td>
            <td>${passBadge}</td>
            <td>
              <button
                type="button"
                class="btn btn-secondary btn-sm"
                data-save-single-score="${escapeHtml(r.student_code)}"
                ${exam.is_locked ? "disabled" : ""}
              >Save</button>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  // ===================================================================
  // Tab 4: View Tab (Tabulator Tables & School CSV Exports)
  // ===================================================================

  function getColumnsForView(viewName) {
    if (viewName === "exam_results") {
      return [
        { title: "Rank", field: "rank", width: 75, hozAlign: "center" },
        { title: "Exam Code", field: "exam_code", width: 115, headerFilter: "input" },
        { title: "Student_code", field: "student_code", width: 135, headerFilter: "input" },
        { title: "student_name", field: "student_name", minWidth: 160, headerFilter: "input" },
        { title: "category", field: "category_code", width: 105, headerFilter: "input" },
        { title: "registered_center_code", field: "registered_center_code", width: 155, headerFilter: "input" },
        { title: "exam_locationCode", field: "exam_locationCode", width: 155, headerFilter: "input" },
        { title: "Exam_Score", field: "Exam_Score", width: 115, hozAlign: "right", sorter: "number" },
        { title: "Max_mark", field: "max_mark", width: 95, hozAlign: "right" },
        { title: "cut_off_mark", field: "cutoff_mark", width: 110, hozAlign: "right" },
        {
          title: "exam_pass",
          field: "pass_status",
          width: 115,
          hozAlign: "center",
          headerFilter: "input",
        },
      ];
    }

    if (viewName === "student_registration") {
      return [
        { title: "student_code", field: "student_code", width: 145, headerFilter: "input" },
        { title: "student_name", field: "student_name", minWidth: 180, headerFilter: "input" },
        { title: "category", field: "category_code", width: 120, headerFilter: "input" },
        { title: "registered_center_code", field: "registered_center_code", width: 170, headerFilter: "input" },
        { title: "Center Name", field: "registered_center_name", minWidth: 180, headerFilter: "input" },
        { title: "ID_card", field: "id_card", width: 160, headerFilter: "input" },
        { title: "DOB", field: "dob", width: 120 },
      ];
    }

    if (viewName === "center_registration") {
      return [
        { title: "center_code", field: "center_code", width: 150, headerFilter: "input" },
        { title: "center_name", field: "center_name", minWidth: 220, headerFilter: "input" },
        { title: "Notes", field: "notes", minWidth: 240, headerFilter: "input" },
        { title: "Registered Students", field: "registered_students_count", width: 165, hozAlign: "right" },
        { title: "Exam Sittings", field: "exam_sittings_count", width: 140, hozAlign: "right" },
      ];
    }

    if (viewName === "exam_metadata") {
      return [
        { title: "Exam Code", field: "exam_code", width: 130, headerFilter: "input" },
        { title: "Exams (Name)", field: "exam_name", minWidth: 200, headerFilter: "input" },
        {
          title: "Categories",
          field: "categories",
          width: 170,
          formatter: (cell) => (cell.getValue() || []).join(", "),
        },
        {
          title: "Qualifiers",
          field: "qualifiers",
          width: 160,
          formatter: (cell) => (cell.getValue() || []).join(", ") || "Round 1",
        },
        { title: "Dates", field: "exam_date", width: 120 },
        { title: "End Date", field: "exam_end_date", width: 120 },
        { title: "Max_mark", field: "max_mark", width: 105, hozAlign: "right" },
        { title: "cut_off_mark", field: "cutoff_mark", width: 115, hozAlign: "right" },
        { title: "Operator", field: "pass_operator", width: 90, hozAlign: "center" },
        { title: "Registered", field: "registered_count", width: 110, hozAlign: "right" },
        { title: "Pass / Fail", field: "pass_count", width: 120, formatter: (cell) => {
          const r = cell.getRow().getData();
          return `${r.pass_count}P / ${r.fail_count}F`;
        }},
      ];
    }

    if (viewName === "exam_registration") {
      return [
        { title: "Exam Code", field: "exam_code", width: 125, headerFilter: "input" },
        { title: "student_code", field: "student_code", width: 140, headerFilter: "input" },
        { title: "student_name", field: "student_name", minWidth: 180, headerFilter: "input" },
        { title: "category", field: "category_code", width: 115, headerFilter: "input" },
        { title: "registered_center_code", field: "registered_center_code", width: 165, headerFilter: "input" },
        { title: "exam_locationCode (Sitting)", field: "exam_locationCode", width: 180, headerFilter: "input" },
        { title: "Sitting School Name", field: "sitting_center_name", minWidth: 180, headerFilter: "input" },
        { title: "Selection Type", field: "selection_type", width: 130, headerFilter: "input" },
      ];
    }

    return [
      { title: "student_code", field: "student_code", width: 140, headerFilter: "input" },
      { title: "student_name", field: "student_name", minWidth: 170, headerFilter: "input" },
      { title: "category", field: "category_code", width: 110, headerFilter: "input" },
      { title: "registered_center_code", field: "registered_center_code", width: 165, headerFilter: "input" },
      { title: "Exams & Scores Summary", field: "exams_summary", minWidth: 320, headerFilter: "input" },
      { title: "Latest Status", field: "latest_outcome", width: 150, headerFilter: "input" },
    ];
  }

  async function loadTabulatorView() {
    const viewName = state.activeViewTable;
    const examCode = document.getElementById("view-exam-filter").value;
    const categoryCode = document.getElementById("view-category-filter").value;
    const centerCode = document.getElementById("view-center-filter").value;
    const centerBasis = document.getElementById("view-center-basis").value;
    const globalSearch = (document.getElementById("view-global-search").value || "").trim().toLowerCase();

    document.getElementById("view-current-title").textContent = `Tabulator Table View: ${viewName}`;

    const qs = new URLSearchParams({
      exam_code: examCode,
      category_code: categoryCode,
      center_code: centerCode,
      center_basis: centerBasis,
    });

    try {
      const data = await apiFetch(`/api/views/table/${encodeURIComponent(viewName)}?${qs.toString()}`);
      let rows = data.rows || [];
      if (globalSearch) {
        rows = rows.filter((r) => JSON.stringify(r).toLowerCase().includes(globalSearch));
      }

      const columns = getColumnsForView(viewName);
      const container = document.getElementById("main-tabulator-grid");

      if (window.Tabulator) {
        if (state.mainTabulator) {
          state.mainTabulator.destroy();
        }
        state.mainTabulator = new window.Tabulator(container, {
          data: rows,
          columns: columns,
          layout: "fitDataStretch",
          pagination: "local",
          paginationSize: 25,
          paginationSizeSelector: [15, 25, 50, 100, 250],
          movableColumns: true,
          placeholder: "No records match the current filter criteria.",
        });
      } else {
        // Fallback table if Tabulator script wasn't loaded
        container.innerHTML = `<pre>${escapeHtml(JSON.stringify(rows, null, 2))}</pre>`;
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ===================================================================
  // Tab 5: Year Admin & Audit Log
  // ===================================================================

  async function loadYearAdminAndAudit() {
    try {
      const yData = await apiFetch("/api/years");
      state.years = yData.years || [];
      renderYearsAdminTable();
      await loadAuditTable();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function renderYearsAdminTable() {
    const cloneSelect = document.getElementById("new-year-clone");
    cloneSelect.innerHTML =
      `<option value="">Start with empty centers table</option>` +
      state.years
        .map((y) => `<option value="${escapeHtml(y.label)}">Clone centers from ${escapeHtml(y.label)}</option>`)
        .join("");

    const tbody = document.getElementById("years-admin-tbody");
    tbody.innerHTML = state.years
      .map((y) => {
        const isCurrent = y.label === state.currentYear;
        const statusBadge =
          y.status === "archived"
            ? `<span class="badge badge-warning">ARCHIVED</span>`
            : `<span class="badge badge-success">ACTIVE</span>`;
        const nextStatus = y.status === "archived" ? "active" : "archived";
        const toggleLabel = y.status === "archived" ? "Unarchive" : "Archive";

        return `
          <tr>
            <td>
              <strong>${escapeHtml(y.label)}</strong>
              ${isCurrent ? `<span class="badge badge-primary" style="margin-left:6px;">Current</span>` : ""}
            </td>
            <td><code>${escapeHtml(y.db_name)}</code></td>
            <td>${statusBadge}</td>
            <td>
              Centers: <strong>${y.center_count ?? 0}</strong> &bull;
              Students: <strong>${y.student_count ?? 0}</strong> &bull;
              Exams: <strong>${y.exam_count ?? 0}</strong>
            </td>
            <td>
              <div class="btn-row">
                ${
                  !isCurrent
                    ? `<button type="button" class="btn btn-primary btn-sm" data-switch-year="${escapeHtml(y.label)}">Switch To</button>`
                    : ""
                }
                <button type="button" class="btn btn-secondary btn-sm" data-toggle-year-id="${y.id}" data-next-status="${nextStatus}">
                  ${toggleLabel}
                </button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  async function loadAuditTable() {
    const entity = document.getElementById("audit-entity-filter").value;
    const qs = entity ? `?entity=${encodeURIComponent(entity)}` : "";
    try {
      const data = await apiFetch(`/api/audit${qs}`);
      const logs = data.audit_logs || [];
      const container = document.getElementById("audit-tabulator-grid");

      if (window.Tabulator) {
        if (state.auditTabulator) {
          state.auditTabulator.destroy();
        }
        state.auditTabulator = new window.Tabulator(container, {
          data: logs,
          layout: "fitColumns",
          pagination: "local",
          paginationSize: 15,
          placeholder: "No audit events recorded yet.",
          columns: [
            { title: "ID", field: "id", width: 65 },
            { title: "Timestamp (UTC)", field: "ts", width: 185 },
            { title: "Admin", field: "username", width: 95 },
            { title: "Action", field: "action", width: 145, headerFilter: "input" },
            { title: "Entity", field: "entity", width: 135, headerFilter: "input" },
            { title: "Record ID", field: "entity_id", width: 140, headerFilter: "input" },
            {
              title: "New Value",
              field: "new_value",
              minWidth: 220,
              formatter: (cell) => {
                const v = cell.getValue();
                return v ? `<code>${escapeHtml(JSON.stringify(v))}</code>` : "—";
              },
            },
          ],
        });
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ===================================================================
  // Event Listeners Binding
  // ===================================================================

  function bindEvents() {
    // Login
    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = document.getElementById("login-error");
      errBox.classList.add("hidden");
      try {
        const username = document.getElementById("login-username").value.trim();
        const password = document.getElementById("login-password").value;
        const res = await apiFetch("/api/auth/login", {
          method: "POST",
          body: JSON.stringify({ username, password }),
        });
        state.username = res.username;
        state.currentYear = res.current_year;
        state.years = res.years || [];
        document.getElementById("login-password").value = "";
        showAppScreen();
        await loadBootstrap();
        showToast(`Signed in as ${res.username}`, "success");
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
      }
    });

    // Logout
    document.getElementById("logout-btn").addEventListener("click", async () => {
      await apiFetch("/api/auth/logout", { method: "POST" });
      showLoginScreen();
    });

    // Global Year Switcher
    document.getElementById("global-year-select").addEventListener("change", async (e) => {
      const label = e.target.value;
      try {
        await apiFetch("/api/years/select", {
          method: "POST",
          body: JSON.stringify({ label }),
        });
        state.currentYear = label;
        await loadBootstrap();
        showToast(`Switched to contest year ${label}`, "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Main Navigation Tabs
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const target = btn.dataset.tab;
        state.activeTab = target;
        document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-panel").forEach((panel) => {
          panel.classList.toggle("hidden", panel.id !== target);
        });

        if (target === "tab-selection") {
          await loadSelectionForSelectedExam();
        } else if (target === "tab-results") {
          await loadResultsForSelectedExam();
        } else if (target === "tab-views") {
          await loadTabulatorView();
        } else if (target === "tab-admin") {
          await loadYearAdminAndAudit();
        }
      });
    });

    // Form Sub-tabs
    document.querySelectorAll("#tab-forms .subnav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const sub = btn.dataset.subtab;
        state.activeSubTab = sub;
        document
          .querySelectorAll("#tab-forms .subnav-btn")
          .forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll("#tab-forms .subtab-panel").forEach((p) => {
          p.classList.toggle("hidden", p.id !== sub);
        });
      });
    });

    // Center Form Submit & Table Actions
    document.getElementById("center-form-reset").addEventListener("click", resetCenterForm);
    document.getElementById("center-list-filter").addEventListener("input", renderCentersFormAndList);

    document.getElementById("center-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const mode = document.getElementById("center-edit-mode").value;
      const center_code = document.getElementById("center-code").value.trim();
      const center_name = document.getElementById("center-name").value.trim();
      const notes = document.getElementById("center-notes").value.trim();

      try {
        if (mode === "edit") {
          await apiFetch(`/api/centers/${encodeURIComponent(center_code)}`, {
            method: "PUT",
            body: JSON.stringify({ center_name, notes }),
          });
          showToast(`Updated center ${center_code}`, "success");
        } else {
          await apiFetch("/api/centers", {
            method: "POST",
            body: JSON.stringify({ center_code, center_name, notes }),
          });
          showToast(`Created center ${center_code}`, "success");
        }
        resetCenterForm();
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("centers-tbody").addEventListener("click", async (e) => {
      const editBtn = e.target.closest("[data-edit-center]");
      if (editBtn) {
        const code = editBtn.dataset.editCenter;
        const c = state.centers.find((item) => item.center_code === code);
        if (!c) return;
        document.getElementById("center-edit-mode").value = "edit";
        document.getElementById("center-form-title").textContent = `Edit Center: ${c.center_code}`;
        document.getElementById("center-submit-btn").textContent = "Update Center";
        const codeInput = document.getElementById("center-code");
        codeInput.value = c.center_code;
        codeInput.disabled = true;
        document.getElementById("center-name").value = c.center_name;
        document.getElementById("center-notes").value = c.notes || "";
        return;
      }

      const delBtn = e.target.closest("[data-del-center]");
      if (delBtn) {
        const code = delBtn.dataset.delCenter;
        if (!window.confirm(`Delete exam center '${code}'?`)) return;
        try {
          await apiFetch(`/api/centers/${encodeURIComponent(code)}`, { method: "DELETE" });
          showToast(`Deleted center ${code}`, "info");
          await loadBootstrap();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    // Student Form Submit & Table Actions
    document.getElementById("student-form-reset").addEventListener("click", resetStudentForm);
    document.getElementById("student-list-cat-filter").addEventListener("change", renderStudentsTableOnly);
    document.getElementById("student-list-center-filter").addEventListener("change", renderStudentsTableOnly);
    document.getElementById("student-list-search").addEventListener("input", renderStudentsTableOnly);

    document.getElementById("student-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const mode = document.getElementById("student-edit-mode").value;
      const payload = {
        student_code: document.getElementById("student-code").value.trim(),
        student_name: document.getElementById("student-name").value.trim(),
        category_code: document.getElementById("student-category").value,
        registered_center_code: document.getElementById("student-center").value,
        id_card: document.getElementById("student-id-card").value.trim(),
        dob: document.getElementById("student-dob").value || null,
      };

      try {
        if (mode === "edit") {
          await apiFetch(`/api/students/${encodeURIComponent(payload.student_code)}`, {
            method: "PUT",
            body: JSON.stringify(payload),
          });
          showToast(`Updated student ${payload.student_code}`, "success");
        } else {
          await apiFetch("/api/students", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          showToast(`Registered student ${payload.student_code}`, "success");
        }
        resetStudentForm();
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("students-tbody").addEventListener("click", async (e) => {
      const editBtn = e.target.closest("[data-edit-student]");
      if (editBtn) {
        const code = editBtn.dataset.editStudent;
        const s = state.students.find((item) => item.student_code === code);
        if (!s) return;
        document.getElementById("student-edit-mode").value = "edit";
        document.getElementById("student-form-title").textContent = `Edit Student: ${s.student_code}`;
        document.getElementById("student-submit-btn").textContent = "Update Student";
        const codeInput = document.getElementById("student-code");
        codeInput.value = s.student_code;
        codeInput.disabled = true;
        document.getElementById("student-name").value = s.student_name;
        document.getElementById("student-category").value = s.category_code;
        document.getElementById("student-center").value = s.registered_center_code;
        document.getElementById("student-id-card").value = s.id_card || "";
        document.getElementById("student-dob").value = s.dob || "";
        return;
      }

      const delBtn = e.target.closest("[data-del-student]");
      if (delBtn) {
        const code = delBtn.dataset.delStudent;
        if (!window.confirm(`Delete student '${code}'?`)) return;
        try {
          await apiFetch(`/api/students/${encodeURIComponent(code)}`, { method: "DELETE" });
          showToast(`Deleted student ${code}`, "info");
          await loadBootstrap();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    // Exam Form Submit & Table Actions
    document.getElementById("exam-form-reset").addEventListener("click", resetExamForm);

    document.getElementById("exam-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const mode = document.getElementById("exam-edit-mode").value;
      const exam_code = document.getElementById("exam-code").value.trim();
      const exam_name = document.getElementById("exam-name").value.trim();
      const categories = Array.from(document.querySelectorAll('input[name="exam-cat-cb"]:checked')).map(
        (el) => el.value
      );
      const qualifiers = Array.from(document.querySelectorAll('input[name="exam-qual-cb"]:checked')).map(
        (el) => el.value
      );
      const exam_date = document.getElementById("exam-date").value || null;
      const exam_end_date = document.getElementById("exam-end-date").value || null;
      const max_mark = document.getElementById("exam-max-mark").value;
      const cutoff_mark = document.getElementById("exam-cutoff-mark").value;
      const pass_operator = document.getElementById("exam-pass-operator").value;

      const payload = {
        exam_code,
        exam_name,
        categories,
        qualifiers,
        exam_date,
        exam_end_date,
        max_mark,
        cutoff_mark: cutoff_mark !== "" ? cutoff_mark : null,
        pass_operator,
      };

      try {
        if (mode === "edit") {
          await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}`, {
            method: "PUT",
            body: JSON.stringify(payload),
          });
          showToast(`Updated exam ${exam_code}`, "success");
        } else {
          await apiFetch("/api/exams", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          showToast(`Created exam ${exam_code}`, "success");
        }
        resetExamForm();
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("exams-tbody").addEventListener("click", async (e) => {
      const editBtn = e.target.closest("[data-edit-exam]");
      if (editBtn) {
        const code = editBtn.dataset.editExam;
        const ex = state.exams.find((item) => item.exam_code === code);
        if (!ex) return;
        document.getElementById("exam-edit-mode").value = "edit";
        document.getElementById("exam-form-title").textContent = `Edit Exam: ${ex.exam_code}`;
        document.getElementById("exam-submit-btn").textContent = "Update Exam Metadata";
        const codeInput = document.getElementById("exam-code");
        codeInput.value = ex.exam_code;
        codeInput.disabled = true;
        document.getElementById("exam-name").value = ex.exam_name;
        document.getElementById("exam-date").value = ex.exam_date || "";
        document.getElementById("exam-end-date").value = ex.exam_end_date || "";
        document.getElementById("exam-max-mark").value = ex.max_mark;
        document.getElementById("exam-cutoff-mark").value =
          ex.cutoff_mark !== null && ex.cutoff_mark !== undefined ? ex.cutoff_mark : "";
        document.getElementById("exam-pass-operator").value = ex.pass_operator || ">=";
        renderExamCheckboxes(ex.categories || [], ex.qualifiers || [], ex.exam_code);
        return;
      }

      const selJump = e.target.closest("[data-goto-select]");
      if (selJump) {
        const code = selJump.dataset.gotoSelect;
        document.getElementById("sel-exam-select").value = code;
        document.querySelector('.nav-tab[data-tab="tab-selection"]').click();
        return;
      }

      const resJump = e.target.closest("[data-goto-results]");
      if (resJump) {
        const code = resJump.dataset.gotoResults;
        document.getElementById("res-exam-select").value = code;
        document.querySelector('.nav-tab[data-tab="tab-results"]').click();
        return;
      }

      const delBtn = e.target.closest("[data-del-exam]");
      if (delBtn) {
        const code = delBtn.dataset.delExam;
        if (!window.confirm(`Delete exam '${code}'?`)) return;
        try {
          await apiFetch(`/api/exams/${encodeURIComponent(code)}`, { method: "DELETE" });
          showToast(`Deleted exam ${code}`, "info");
          await loadBootstrap();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    // Tab 2: Selection & Registration Events
    document.getElementById("sel-exam-select").addEventListener("change", loadSelectionForSelectedExam);
    document.getElementById("sel-category-filter").addEventListener("change", renderSelectionTables);
    document.getElementById("sel-default-center").addEventListener("change", renderSelectionTables);
    document.getElementById("sel-eligible-search").addEventListener("input", renderSelectionTables);
    document.getElementById("sel-override-search").addEventListener("input", renderSelectionTables);
    document.getElementById("sel-reg-center-filter").addEventListener("change", renderSelectionTables);
    document.getElementById("sel-registered-search").addEventListener("input", renderSelectionTables);

    document.getElementById("sel-eligible-tbody").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-select-eligible]");
      if (!btn) return;
      const student_code = btn.dataset.selectEligible;
      const exam_code = document.getElementById("sel-exam-select").value;
      const centerSel = document.querySelector(
        `select.eligible-center-select[data-student-center="${CSS.escape(student_code)}"]`
      );
      const sitting_center_code = centerSel ? centerSel.value : "";

      try {
        await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/registrations`, {
          method: "POST",
          body: JSON.stringify({ student_code, sitting_center_code, allow_override: false }),
        });
        showToast(`Selected ${student_code} for ${exam_code}`, "success");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("sel-select-all-btn").addEventListener("click", async () => {
      const exam_code = document.getElementById("sel-exam-select").value;
      if (!exam_code) return;
      const buttons = Array.from(document.querySelectorAll("[data-select-eligible]"));
      if (!buttons.length) {
        showToast("No eligible candidates shown to select.", "info");
        return;
      }

      const items = buttons.map((btn) => {
        const student_code = btn.dataset.selectEligible;
        const centerSel = document.querySelector(
          `select.eligible-center-select[data-student-center="${CSS.escape(student_code)}"]`
        );
        return {
          student_code,
          sitting_center_code: centerSel ? centerSel.value : "",
          allow_override: false,
        };
      });

      try {
        const res = await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/registrations`, {
          method: "POST",
          body: JSON.stringify({ items }),
        });
        showToast(`Registered ${res.count} eligible student(s) for ${exam_code}`, "success");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("sel-override-tbody").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-select-override]");
      if (!btn) return;
      const student_code = btn.dataset.selectOverride;
      const exam_code = document.getElementById("sel-exam-select").value;
      const centerSel = document.querySelector(
        `select.override-center-select[data-student-center="${CSS.escape(student_code)}"]`
      );
      const sitting_center_code = centerSel ? centerSel.value : "";

      if (
        !window.confirm(
          `Select '${student_code}' for '${exam_code}' as a MANUAL OVERRIDE? This will be flagged as 'override' and recorded in the audit log.`
        )
      ) {
        return;
      }

      try {
        await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/registrations`, {
          method: "POST",
          body: JSON.stringify({ student_code, sitting_center_code, allow_override: true }),
        });
        showToast(`Override-selected ${student_code} for ${exam_code}`, "info");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("sel-registered-tbody").addEventListener("change", async (e) => {
      const sel = e.target.closest("select.reg-inline-center-select");
      if (!sel) return;
      const student_code = sel.dataset.studentCenter;
      const sitting_center_code = sel.value;
      const exam_code = document.getElementById("sel-exam-select").value;

      try {
        await apiFetch(
          `/api/exams/${encodeURIComponent(exam_code)}/registrations/${encodeURIComponent(student_code)}`,
          {
            method: "PUT",
            body: JSON.stringify({ sitting_center_code }),
          }
        );
        showToast(`Updated sitting center for ${student_code} to ${sitting_center_code}`, "success");
        await loadSelectionForSelectedExam();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("sel-registered-tbody").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-remove-reg]");
      if (!btn) return;
      const student_code = btn.dataset.removeReg;
      const exam_code = document.getElementById("sel-exam-select").value;

      try {
        await apiFetch(
          `/api/exams/${encodeURIComponent(exam_code)}/registrations/${encodeURIComponent(student_code)}`,
          { method: "DELETE" }
        );
        showToast(`Removed ${student_code} from ${exam_code}`, "info");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("sel-export-school-zip-btn").addEventListener("click", () => {
      const exam_code = document.getElementById("sel-exam-select").value;
      if (!exam_code) return;
      window.location.href = buildExportUrl("/api/export/all-schools-zip", {
        exam_code,
        mode: "registration",
        center_basis: "sitting",
      });
    });

    document.getElementById("sel-export-csv-btn").addEventListener("click", () => {
      const exam_code = document.getElementById("sel-exam-select").value;
      if (!exam_code) return;
      window.location.href = buildExportUrl("/api/export/school-csv", {
        exam_code,
        mode: "registration",
        center_basis: "sitting",
      });
    });

    // Tab 3: Results & Confirmation Events
    document.getElementById("res-exam-select").addEventListener("change", loadResultsForSelectedExam);
    document.getElementById("res-center-filter").addEventListener("change", renderResultsTableOnly);
    document.getElementById("res-search-input").addEventListener("input", renderResultsTableOnly);
    document.getElementById("confirm-cutoff-input").addEventListener("input", updateLivePassFailPreview);
    document.getElementById("confirm-operator-select").addEventListener("change", updateLivePassFailPreview);
    document.getElementById("res-scores-tbody").addEventListener("input", updateLivePassFailPreview);

    document.getElementById("res-scores-tbody").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-save-single-score]");
      if (!btn) return;
      const student_code = btn.dataset.saveSingleScore;
      const exam_code = document.getElementById("res-exam-select").value;
      const inputEl = document.querySelector(
        `input.score-input[data-score-student="${CSS.escape(student_code)}"]`
      );
      if (!inputEl || inputEl.value.trim() === "") {
        showToast("Enter a numeric score before saving.", "error");
        return;
      }

      try {
        await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/results`, {
          method: "POST",
          body: JSON.stringify({ student_code, score: inputEl.value.trim() }),
        });
        showToast(`Saved score for ${student_code}`, "success");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("res-save-all-btn").addEventListener("click", async () => {
      const exam_code = document.getElementById("res-exam-select").value;
      if (!exam_code) return;
      const inputs = Array.from(document.querySelectorAll("input.score-input"));
      const items = inputs
        .filter((el) => el.value.trim() !== "")
        .map((el) => ({
          student_code: el.dataset.scoreStudent,
          score: el.value.trim(),
        }));

      if (!items.length) {
        showToast("Enter at least one score to save.", "error");
        return;
      }

      try {
        await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/results`, {
          method: "POST",
          body: JSON.stringify({ items }),
        });
        showToast(`Saved ${items.length} score(s) for ${exam_code}`, "success");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("confirm-pass-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const exam_code = document.getElementById("res-exam-select").value;
      const cutoff_mark = document.getElementById("confirm-cutoff-input").value;
      const pass_operator = document.getElementById("confirm-operator-select").value;

      if (!exam_code) return;
      if (
        !window.confirm(
          `Confirm Pass/Fail for '${exam_code}' using rule (score ${pass_operator} ${cutoff_mark}) and LOCK this exam?`
        )
      ) {
        return;
      }

      try {
        const res = await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/confirm`, {
          method: "POST",
          body: JSON.stringify({ cutoff_mark, pass_operator }),
        });
        showToast(
          `Confirmed ${exam_code}: ${res.pass_count} PASSED, ${res.fail_count} FAILED (Exam Locked)`,
          "success"
        );
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("res-unlock-btn").addEventListener("click", async () => {
      const exam_code = document.getElementById("res-exam-select").value;
      if (!exam_code) return;
      const reason = window.prompt(
        `Enter audit reason for unlocking '${exam_code}' (any edits will require re-confirming Pass/Fail):`,
        "Score correction needed"
      );
      if (reason === null) return;

      try {
        await apiFetch(`/api/exams/${encodeURIComponent(exam_code)}/unlock`, {
          method: "POST",
          body: JSON.stringify({ reason }),
        });
        showToast(`Unlocked ${exam_code} for edits. Remember to re-confirm when done.`, "info");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("res-export-zip-btn").addEventListener("click", () => {
      const exam_code = document.getElementById("res-exam-select").value;
      if (!exam_code) return;
      window.location.href = buildExportUrl("/api/export/all-schools-zip", {
        exam_code,
        mode: "results",
        center_basis: "sitting",
      });
    });

    // Tab 4: View Tab & School Exports
    document.querySelectorAll(".view-switch-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.activeViewTable = btn.dataset.view;
        document
          .querySelectorAll(".view-switch-btn")
          .forEach((b) => b.classList.toggle("active", b === btn));
        await loadTabulatorView();
      });
    });

    document.getElementById("view-exam-filter").addEventListener("change", loadTabulatorView);
    document.getElementById("view-category-filter").addEventListener("change", loadTabulatorView);
    document.getElementById("view-center-filter").addEventListener("change", loadTabulatorView);
    document.getElementById("view-center-basis").addEventListener("change", loadTabulatorView);
    document.getElementById("view-global-search").addEventListener("input", loadTabulatorView);

    document.getElementById("view-download-tabulator-csv").addEventListener("click", () => {
      if (state.mainTabulator) {
        state.mainTabulator.download("csv", `MOMC_${state.currentYear}_${state.activeViewTable}.csv`);
      }
    });

    document.getElementById("view-export-school-reg-csv").addEventListener("click", () => {
      window.location.href = buildExportUrl("/api/export/school-csv", {
        exam_code: document.getElementById("view-exam-filter").value,
        center_code: document.getElementById("view-center-filter").value,
        center_basis: document.getElementById("view-center-basis").value,
        mode: "registration",
      });
    });

    document.getElementById("view-export-school-res-csv").addEventListener("click", () => {
      window.location.href = buildExportUrl("/api/export/school-csv", {
        exam_code: document.getElementById("view-exam-filter").value,
        center_code: document.getElementById("view-center-filter").value,
        center_basis: document.getElementById("view-center-basis").value,
        mode: "results",
      });
    });

    document.getElementById("view-export-all-schools-reg-zip").addEventListener("click", () => {
      window.location.href = buildExportUrl("/api/export/all-schools-zip", {
        exam_code: document.getElementById("view-exam-filter").value,
        center_basis: document.getElementById("view-center-basis").value,
        mode: "registration",
      });
    });

    document.getElementById("view-export-all-schools-res-zip").addEventListener("click", () => {
      window.location.href = buildExportUrl("/api/export/all-schools-zip", {
        exam_code: document.getElementById("view-exam-filter").value,
        center_basis: document.getElementById("view-center-basis").value,
        mode: "results",
      });
    });

    // Tab 5: Year Admin & Audit Log
    document.getElementById("create-year-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const label = document.getElementById("new-year-label").value.trim();
      const clone_centers_from = document.getElementById("new-year-clone").value;
      try {
        const res = await apiFetch("/api/years", {
          method: "POST",
          body: JSON.stringify({ label, clone_centers_from }),
        });
        document.getElementById("new-year-label").value = "";
        state.currentYear = res.current_year;
        showToast(`Created contest year ${label} (${res.year.db_name})`, "success");
        await loadBootstrap();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    document.getElementById("years-admin-tbody").addEventListener("click", async (e) => {
      const switchBtn = e.target.closest("[data-switch-year]");
      if (switchBtn) {
        const label = switchBtn.dataset.switchYear;
        try {
          await apiFetch("/api/years/select", {
            method: "POST",
            body: JSON.stringify({ label }),
          });
          state.currentYear = label;
          await loadBootstrap();
          showToast(`Switched active database to ${label}`, "info");
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const toggleBtn = e.target.closest("[data-toggle-year-id]");
      if (toggleBtn) {
        const id = toggleBtn.dataset.toggleYearId;
        const status = toggleBtn.dataset.nextStatus;
        try {
          await apiFetch(`/api/years/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: JSON.stringify({ status }),
          });
          showToast(`Updated year status to ${status.toUpperCase()}`, "success");
          await loadBootstrap();
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    document.getElementById("audit-entity-filter").addEventListener("change", loadAuditTable);
    document.getElementById("refresh-audit-btn").addEventListener("click", loadAuditTable);

    document.getElementById("change-password-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const current_password = document.getElementById("cp-current").value;
      const new_password = document.getElementById("cp-new").value;
      try {
        const res = await apiFetch("/api/auth/password", {
          method: "POST",
          body: JSON.stringify({ current_password, new_password }),
        });
        document.getElementById("cp-current").value = "";
        document.getElementById("cp-new").value = "";
        showToast(res.message || "Password updated", "success");
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    checkSessionAndInit();
  });
})();
