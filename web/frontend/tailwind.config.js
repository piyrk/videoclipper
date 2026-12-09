/** @type {import('tailwindcss').Config} */
// Design tokens shared with Piyush's ClimateRice restyle for family
// resemblance: paper ground, ink text, emerald primary, Host Grotesk for
// display/body and JetBrains Mono for numbers.
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        paper: '#faf9f6',
        ink: {
          DEFAULT: '#1c2a21',
          soft: '#29362d',
          muted: '#5c6a60',
          faint: '#9ea49e',
        },
        brand: {
          50: '#ecfdf5',
          100: '#d1fae5',
          500: '#10b981',
          600: '#059669',
          700: '#047857',
          800: '#065f46',
          900: '#064e3b',
          950: '#022c22',
        },
      },
      fontFamily: {
        sans: ['"Host Grotesk"', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'monospace'],
      },
      // Restyle pass: layered, soft depth. `card` is the resting state,
      // `lift` the hover state, `stage` the deep shadow under the dark
      // cinematic panels, `glow` the emerald halo on primary media.
      boxShadow: {
        card: '0 1px 2px rgba(28,42,33,0.05), 0 8px 24px -12px rgba(28,42,33,0.12)',
        lift: '0 2px 4px rgba(28,42,33,0.06), 0 16px 32px -12px rgba(28,42,33,0.22)',
        stage: '0 2px 6px rgba(2,20,14,0.35), 0 24px 48px -16px rgba(2,20,14,0.5)',
        glow: '0 0 0 1px rgba(16,185,129,0.35), 0 12px 32px -8px rgba(4,120,87,0.45)',
        inset: 'inset 0 1px 0 rgba(255,255,255,0.65)',
      },
      borderRadius: {
        '4xl': '2rem',
      },
      keyframes: {
        shimmer: {
          '0%': { backgroundPosition: '-400px 0' },
          '100%': { backgroundPosition: '400px 0' },
        },
        'step-ping': {
          '0%': { boxShadow: '0 0 0 0 rgba(4,120,87,0.45)' },
          '70%': { boxShadow: '0 0 0 7px rgba(4,120,87,0)' },
          '100%': { boxShadow: '0 0 0 0 rgba(4,120,87,0)' },
        },
        'bar-sheen': {
          '0%': { transform: 'translateX(-100%)' },
          '100%': { transform: 'translateX(250%)' },
        },
        'toast-in': {
          '0%': { opacity: '0', transform: 'translateY(14px) scale(0.97)' },
          '100%': { opacity: '1', transform: 'translateY(0) scale(1)' },
        },
      },
      animation: {
        shimmer: 'shimmer 1.6s linear infinite',
        'step-ping': 'step-ping 1.8s cubic-bezier(0,0,0.2,1) infinite',
        'bar-sheen': 'bar-sheen 1.8s ease-in-out infinite',
        'toast-in': 'toast-in 0.28s cubic-bezier(0.21, 1.02, 0.73, 1) both',
      },
    },
  },
  plugins: [],
}
