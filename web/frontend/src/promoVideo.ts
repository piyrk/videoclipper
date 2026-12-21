/* Promo video shown on the Factory homepage.
 * After uploading universal-clipper-promo.mp4 to YouTube, paste the
 * video link or ID here (or paste it in the homepage section itself —
 * that saves to this browser). Empty = placeholder, no fake video. */
export const PROMO_YOUTUBE = ''

export function youtubeId(input: string): string {
  const s = input.trim()
  if (/^[A-Za-z0-9_-]{11}$/.test(s)) return s
  const m = s.match(/(?:youtube\.com\/(?:watch\?v=|shorts\/|embed\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/)
  return m ? m[1] : ''
}
