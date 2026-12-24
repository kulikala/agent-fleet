// Packed data: the text `fdz1:` followed by base64 of zlib-compressed UTF-8 JSON.
// The status in the page's script elements and the assets read from /_blob/<id> both use this form
const MARK = 'fdz1:'

export async function unpack (text: string): Promise<any> {
  const s = text.trim()
  if (!s.startsWith(MARK)) throw new Error('unknown packed form')
  const bin = atob(s.slice(MARK.length))
  const bytes = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('deflate'))
  return JSON.parse(await new Response(stream).text())
}
