"use strict";
// The Courses pane: start or continue a course with someone, see how each learner is doing,
// sign a finished lesson off, read a test's report and make a certificate. Loaded after app.js and uses its helpers.

const courseDay = (iso) => { const when = new Date(iso); return Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString([], { day: "numeric", month: "short" }); };

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

let courseList = [];

// Whether people who sign in from their own device (Settings) may take the picked course.
function showShare() {
  const course = courseList.find((item) => item.id === $("course-pick").value);
  $("course-share").checked = Boolean(course?.shared);
}

async function loadCourses() {
  let data;
  try { data = await api("GET", "/api/courses"); } catch (error) { $("courses-error").textContent = error.message; return; }
  $("courses-error").textContent = data.problems.join("\n");
  const pick = $("course-pick");
  const before = pick.value;
  pick.replaceChildren(...data.courses.map((course) => el("option", { value: course.id, text: capital(course.title) })));
  if (data.courses.some((course) => course.id === before)) pick.value = before;
  courseList = data.courses;
  $("course-share-row").hidden = !data.members && !data.courses.some((course) => course.shared);
  showShare();
  $("course-names").replaceChildren(...[...new Set(data.learners.filter((item) => !item.signs_in).map((item) => item.name))].map((name) => el("option", { value: name })));
  $("course-form").hidden = !data.courses.length;
  $("courses-empty").hidden = Boolean(data.courses.length);
  $("courses-folder").textContent = data.folder;
  $("learner-heading").hidden = !data.learners.length;
  $("learner-list").replaceChildren(...data.learners.map((item) => learnerRow(item, data.courses.find((course) => course.id === item.course))));
}

function learnerRow(item, course) {
  const lessons = el("ul", { class: "learner-lessons" }, ...item.lessons.map((lesson) => {
    if (lesson.test) {
      return el("li", {}, el("span", { class: "lesson-name", text: `${lesson.label}: ${lesson.title}` }), el("span", { class: "hint", text: `${capital(lesson.test.state)}.` }),
        lesson.test.review ? reviewForm(item, lesson) : null);
    }
    const facts = [lesson.answered ? `${lesson.first_time} of ${lesson.finished ? lesson.checks : lesson.answered} right first time` : "", lesson.skipped ? `${lesson.skipped} skipped` : ""].filter(Boolean).join(", ");
    const state = lesson.signed_off ? `Signed off ${courseDay(lesson.signed_off.at)}` : lesson.finished ? `Finished ${courseDay(lesson.finished)}` : "In progress";
    const row = el("li", {}, el("span", { class: "lesson-name", text: `${lesson.label}: ${lesson.title}` }), el("span", { class: "hint", text: [state, facts].filter(Boolean).join(". ") }));
    if (lesson.finished && !lesson.signed_off) {
      row.append(el("button", { class: "ghost", type: "button", text: "Sign off", "aria-label": `Sign off ${lesson.label} for ${item.name}`, onclick: async () => {
        try { await api("POST", "/api/courses/sign-off", { learner: item.learner, course: item.course, lesson: lesson.id }); await loadCourses(); }
        catch (error) { $("courses-error").textContent = error.message; }
      } }));
    }
    return row;
  }));
  const said = [...item.questions.map((entry) => ["Asked", entry.q]), ...item.written.map((entry) => [entry.q, entry.answer])];
  const words = said.length ? el("details", {}, el("summary", { text: `Questions and answers (${said.length})` }),
    el("dl", { class: "learner-words" }, ...said.flatMap(([label, text]) => [el("dt", { text: label }), el("dd", { text })]))) : null;
  return el("li", { class: "learner" },
    el("strong", { text: item.name }), el("span", { class: "hint", text: `${capital(course.title)}. At ${item.at}.${item.signs_in ? " On their own device." : ""}` }), lessons, certificatePart(item), words,
    item.signs_in ? null : el("button", { class: "ghost", type: "button", text: "Continue", "aria-label": `Continue ${course.title} with ${item.name}`, onclick: () => startCourse(item.course, item.name) }));
}

// One press sends it; what went wrong is said beside the form, where the person is looking.
function courseForm(attributes, parts, submit) {
  const problem = el("p", { class: "error", role: "alert", hidden: true });
  const form = el("form", { class: "course-form", ...attributes }, ...parts, problem);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    problem.hidden = true;
    try { await submit(form); await loadCourses(); } catch (error) { problem.textContent = error.message; problem.hidden = false; }
  });
  return form;
}

function reviewForm(item, lesson) {
  const review = lesson.test.review;
  const parts = review.parts.map((part, index) => el("fieldset", {},
    el("legend", { text: part.q }), el("p", { class: "report-answer", text: part.answer }),
    ...part.points.map((point, place) => el("label", { class: "check" }, el("input", { type: "checkbox", name: "met", value: `${index}.${place}` }), ` ${point}`))));
  const form = courseForm({ "aria-label": `Review for ${item.name}` }, [
    el("p", { class: "hint", text: `Test ${review.number}. Codes checked by the app: ${review.found.length} of ${review.all} found, ${review.needed} needed. Tick each point the report really makes. ${review.pass}% of them is a pass.` }),
    ...parts,
    review.live ? el("label", { class: "check" }, el("input", { type: "checkbox", name: "live" }), " They explained the whole test to me live, and could answer my questions") : null,
    el("label", {}, "What to put right, if it goes back", el("textarea", { name: "note", rows: 3, maxlength: 1000 })),
    el("label", {}, "Your name (not the learner)", el("input", { name: "reviewer", type: "text", maxlength: 40, autocomplete: "off", required: true })),
    el("button", { class: "primary", type: "submit", text: "Save my review" })], async () => {
    const verdict = await api("POST", "/api/courses/review", { learner: item.learner, course: item.course, lesson: lesson.id, reviewer: form.elements.reviewer.value,
      met: [...form.querySelectorAll('[name="met"]:checked')].map((box) => box.value), live: Boolean(form.elements.live?.checked), note: form.elements.note.value });
    $("courses-said").textContent = verdict.passed ? `${item.name} passed: ${verdict.met} of ${verdict.points} points.` : `The report went back to ${item.name}: ${verdict.met} of ${verdict.points} points.`;
  });
  return el("details", {}, el("summary", { text: "Read the report" }), form);
}

function certificatePart(item) {
  if (item.certificate) {
    return el("div", { class: "certificate" }, el("span", { text: `Certificate ${item.certificate}` }), el("button", { class: "ghost", type: "button", text: "Open to print", "aria-label": `Open ${item.name}'s certificate to print`, onclick: async () => {
      try { await api("POST", `/api/courses/certificates/${item.certificate}/open`, {}); } catch (error) { $("courses-error").textContent = error.message; }
    } }));
  }
  if (!item.ready) return null;
  const form = courseForm({ "aria-label": `Certificate for ${item.name}` }, [
    el("strong", { text: "Everything for the certificate is done" }),
    el("label", {}, "Learner's full name", el("input", { name: "holder", type: "text", maxlength: 40, autocomplete: "off", required: true })),
    el("label", {}, "Signed by (not the learner)", el("input", { name: "signer", type: "text", maxlength: 40, autocomplete: "off", required: true })),
    el("button", { class: "primary", type: "submit", text: "Make the certificate" })], async () => {
    const facts = await api("POST", "/api/courses/certificate", { learner: item.learner, course: item.course, name: form.elements.holder.value, signer: form.elements.signer.value });
    $("courses-said").textContent = `Certificate ${facts.number} is ready.`;
  });
  return form;
}

async function startCourse(course, learner) {
  $("courses-error").textContent = "";
  if (state.runId) { $("courses-error").textContent = "Wait for the answer being written, then start."; return; }
  try {
    const conversation = await api("POST", "/api/courses/start", { course, learner });
    state.conversationId = conversation.id;
    renderConversation(conversation);
    await refresh();
    $("course-learner").value = "";
    await send("Start");
  } catch (error) { $("courses-error").textContent = error.message; }
}

$("course-form").addEventListener("submit", (event) => { event.preventDefault(); startCourse($("course-pick").value, $("course-learner").value); });
$("course-pick").addEventListener("change", showShare);
$("course-share").addEventListener("change", async () => {
  try { await api("POST", "/api/courses/share", { course: $("course-pick").value, on: $("course-share").checked }); $("courses-error").textContent = ""; }
  catch (error) { $("courses-error").textContent = error.message; }
  await loadCourses();
});
document.querySelector('.rail [data-view="courses"]').addEventListener("click", loadCourses);
document.addEventListener("course-turn", () => { if (!document.querySelector('[data-pane="courses"]').hidden) loadCourses(); });
