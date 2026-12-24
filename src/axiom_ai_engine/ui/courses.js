"use strict";
// The Courses pane: start or continue a course with someone, see how each learner is doing,
// and sign a finished lesson off. Loaded after app.js and uses its helpers.

const courseDay = (iso) => { const when = new Date(iso); return Number.isNaN(when.getTime()) ? "" : when.toLocaleDateString([], { day: "numeric", month: "short" }); };

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

async function loadCourses() {
  let data;
  try { data = await api("GET", "/api/courses"); } catch (error) { $("courses-error").textContent = error.message; return; }
  $("courses-error").textContent = data.problems.join("\n");
  const pick = $("course-pick");
  const before = pick.value;
  pick.replaceChildren(...data.courses.map((course) => el("option", { value: course.id, text: capital(course.title) })));
  if (data.courses.some((course) => course.id === before)) pick.value = before;
  $("course-names").replaceChildren(...[...new Set(data.learners.map((item) => item.name))].map((name) => el("option", { value: name })));
  $("course-form").hidden = !data.courses.length;
  $("courses-empty").hidden = Boolean(data.courses.length);
  $("courses-folder").textContent = data.folder;
  $("learner-heading").hidden = !data.learners.length;
  $("learner-list").replaceChildren(...data.learners.map((item) => learnerRow(item, data.courses.find((course) => course.id === item.course))));
}

function learnerRow(item, course) {
  const lessons = el("ul", { class: "learner-lessons" }, ...item.lessons.map((lesson) => {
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
    el("strong", { text: item.name }), el("span", { class: "hint", text: `${capital(course.title)}. At ${item.at}.` }), lessons, words,
    el("button", { class: "ghost", type: "button", text: "Continue", "aria-label": `Continue ${course.title} with ${item.name}`, onclick: () => startCourse(item.course, item.name) }));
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
document.querySelector('.rail [data-view="courses"]').addEventListener("click", loadCourses);
document.addEventListener("course-turn", () => { if (!document.querySelector('[data-pane="courses"]').hidden) loadCourses(); });
