// 日期代表本地日历上的一天，避免 UTC 转换令截止日提前。
export function localDay(offset = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offset);
  return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, "0"), String(d.getDate()).padStart(2, "0")].join("-");
}

export function bucket(task) {
  if (task.status === "done") return "done";
  if (!task.due_date) return "unscheduled";
  if (task.due_date < localDay()) return "overdue";
  if (task.due_date === localDay()) return "today";
  return task.due_date <= localDay(7) ? "week" : "later";
}

export function prioritize(tasks) {
  return [...tasks].sort((a, b) =>
    Number(a.status === "done") - Number(b.status === "done") ||
    (a.due_date || "9999-99-99").localeCompare(b.due_date || "9999-99-99") ||
    b.priority - a.priority || a.id - b.id);
}

export function exportPlan(tasks, paperName, experiments) {
  const lines = [`科研任务清单 · ${localDay()} · ${tasks.length} 项`, ""];
  for (const t of tasks) {
    const experiment = experiments.find(e => e.id === t.experiment_id);
    lines.push(`${t.status === "done" ? "☑" : "☐"} ${t.title}  ·  P${t.priority}  ·  ${t.due_date || "未排期"}`,
      [paperName(t.paper_id), experiment?.run_code, t.source_ref, t.task_type].filter(Boolean).join(" / "),
      t.content || "", "");
  }
  const url = URL.createObjectURL(new Blob(["\uFEFF", lines.join("\r\n")], { type: "text/plain;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `PaperOps-${localDay()}.txt`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
