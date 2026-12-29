export function downloadReport(report: { filename: string; media_type: string; markdown: string }) {
  const url = URL.createObjectURL(new Blob([report.markdown], { type: report.media_type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = report.filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}
