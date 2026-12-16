// jobpipe: paste into the Sheet once (Extensions > Apps Script), then Save. A simple trigger, so it needs no
// permissions: it can only edit this spreadsheet.
//
// Ticking "mark applied" (column A) on the "Apply these first" tab ticks that job's `applied` box in "All Jobs".
// The list hides applied jobs, so the row then drops off it. The box acts as a button and clears itself: the list
// re-sorts, so a tick left in place would sit next to a different job. To undo, untick the job in All Jobs.
const LIST = 'Apply these first', JOBS = 'All Jobs';

function onEdit(e) {
  const box = e.range, list = box.getSheet();
  if (list.getName() !== LIST || box.getColumn() !== 1 || box.getRow() < 2 || box.getNumRows() !== 1
      || String(e.value).toUpperCase() !== 'TRUE') return;
  const head = list.getRange(1, 1, 1, list.getLastColumn()).getValues()[0];
  const jobId = list.getRange(box.getRow(), head.indexOf('job_id') + 1).getValue();
  box.setValue(false);
  if (!jobId) return;
  const jobs = e.source.getSheetByName(JOBS);
  const jobsHead = jobs.getRange(1, 1, 1, jobs.getLastColumn()).getValues()[0];
  const ids = jobs.getRange(2, jobsHead.indexOf('job_id') + 1, Math.max(jobs.getLastRow() - 1, 1), 1).getValues();
  const row = ids.findIndex(r => r[0] === jobId);
  if (row >= 0) jobs.getRange(row + 2, jobsHead.indexOf('applied') + 1).setValue(true);
}
