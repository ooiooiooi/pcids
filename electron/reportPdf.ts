import { app, BrowserWindow } from 'electron'
import { mkdirSync } from 'node:fs'
import { writeFile } from 'node:fs/promises'
import path from 'node:path'

export async function renderReportPdf(source: string, output: string): Promise<void> {
  try {
    const profile = path.join(path.dirname(output), 'profile')
    mkdirSync(profile, { recursive: true })
    app.setPath('userData', profile)
    await app.whenReady()
    const window = new BrowserWindow({
      show: false,
      webPreferences: { javascript: false },
    })
    try {
      await window.loadFile(source)
      const pdf = await window.webContents.printToPDF({
        preferCSSPageSize: true,
        printBackground: true,
      })
      await writeFile(output, pdf)
    } finally {
      window.destroy()
    }
    app.exit(0)
  } catch (error) {
    console.error('PDF rendering failed', error)
    app.exit(1)
  }
}
