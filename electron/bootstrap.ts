const reportSwitchIndex = process.argv.indexOf('--pcids-report-pdf')
if (reportSwitchIndex >= 0) {
  const { renderReportPdf } = require('./reportPdf') as typeof import('./reportPdf')
  void renderReportPdf(process.argv[reportSwitchIndex + 1], process.argv[reportSwitchIndex + 2])
} else {
  require('./main')
}
