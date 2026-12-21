/* Promo video shown on the Factory homepage.
 * The vertical promo is live on Instagram (@gtaalone) and embedded
 * below. After uploading universal-clipper-promo.mp4 to YouTube,
 * paste the video link or ID in PROMO_YOUTUBE (or in the homepage
 * section itself — that saves to this browser) and the 16:9 film
 * takes over. No binary video is committed to the repo. */
export const PROMO_INSTAGRAM = 'https://www.instagram.com/reel/DhN-XCzv7f-/'
export const PROMO_YOUTUBE = ''

export function youtubeId(input: string): string {
  const s = input.trim()
  if (/^[A-Za-z0-9_-]{11}$/.test(s)) return s
  const m = s.match(/(?:youtube\.com\/(?:watch\?v=|shorts\/|embed\/)|youtu\.be\/)([A-Za-z0-9_-]{11})/)
  return m ? m[1] : ''
}

export function instagramEmbed(input: string): string {
  const m = input.trim().match(/instagram\.com\/(?:reel|p)\/([A-Za-z0-9_-]+)/)
  return m ? `https://www.instagram.com/reel/${m[1]}/embed` : ''
}
