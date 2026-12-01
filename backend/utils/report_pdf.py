"""Portable PDF download renderer with built-in Chinese CID font support."""
from html.parser import HTMLParser
from io import BytesIO
from xml.sax.saxutils import escape


class ReportText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.current = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style', 'head'}:
            self.hidden += 1
        if not self.hidden and tag in {'p', 'div', 'tr', 'h1', 'h2', 'h3', 'br'}:
            self.flush()

    def handle_endtag(self, tag):
        if tag in {'script', 'style', 'head'}:
            self.hidden = max(0, self.hidden - 1)
        if not self.hidden and tag in {'p', 'div', 'tr', 'h1', 'h2', 'h3'}:
            self.flush()
        elif not self.hidden and tag in {'td', 'th'}:
            self.current.append(' | ')

    def handle_data(self, text):
        if not self.hidden and text.strip():
            self.current.append(text.strip())

    def flush(self):
        text = ' '.join(self.current).strip(' |')
        if text:
            self.lines.append(text)
        self.current = []


def render_report_pdf(html):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    parser = ReportText()
    parser.feed(html)
    parser.flush()
    pdfmetrics.registerFont(UnicodeCIDFont('STSong-Light'))
    style = ParagraphStyle('report', fontName='STSong-Light', fontSize=10, leading=16, wordWrap='CJK')
    output = BytesIO()
    document = SimpleDocTemplate(output, title='通信协议验证报告', leftMargin=36, rightMargin=36)
    flow = []
    for line in parser.lines:
        flow.extend([Paragraph(escape(line), style), Spacer(1, 5)])
    document.build(flow)
    return output.getvalue()
