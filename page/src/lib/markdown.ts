// Turn the result of a request (Markdown) into safe HTML. The result is a string from the DB, so it is always sanitised
import { marked } from 'marked'
import DOMPurify from 'dompurify'

// Links open in a new tab (without leaving the page)
DOMPurify.addHook('afterSanitizeAttributes', node => {
  // Relative links inside files cannot be opened here, so they are not links
  if (node.tagName === 'A' && !/^(https?|mailto):/i.test(node.getAttribute('href') || '')) node.removeAttribute('href')
  else if (node.tagName === 'A') { node.setAttribute('target', '_blank'); node.setAttribute('rel', 'noopener noreferrer') }
})
const OPTIONS = { FORBID_TAGS: ['style', 'img', 'form', 'input', 'button'], FORBID_ATTR: ['style'] }

// Line breaks are shown as line breaks (a one-line result looks like plain text)
export const renderMarkdown = (s: string): string => DOMPurify.sanitize(marked.parse(s || '', { gfm: true, breaks: true, async: false }) as string, OPTIONS)
// For places that need one line (list rows): no paragraphs, inline syntax only
export const renderInline = (s: string): string => DOMPurify.sanitize(marked.parseInline((s || '').replace(/\s*\n\s*/g, ' '), { gfm: true, async: false }) as string, OPTIONS)
// For Markdown files. HTML in a document is shown after removing attributes that change the look and elements that load external content. Front matter (between ---) is shown as is
const FILE_OPTIONS = { USE_PROFILES: { html: true }, FORBID_TAGS: [...OPTIONS.FORBID_TAGS, 'picture', 'source', 'video', 'audio', 'track', 'select', 'textarea', 'dialog'], FORBID_ATTR: ['style', 'class', 'id', 'name', 'background', 'popover', 'popovertarget'], ALLOW_DATA_ATTR: false }
export function renderFile (s: string): string {
  const m = /^---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/.exec(s)
  const head = m ? '<pre>' + m[1].replace(/&/g, '&amp;').replace(/</g, '&lt;') + '</pre>\n' : ''
  return DOMPurify.sanitize(head + marked.parse(m ? s.slice(m[0].length) : s, { gfm: true, async: false }), FILE_OPTIONS)
}
