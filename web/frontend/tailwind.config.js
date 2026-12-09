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
    },
  },
  plugins: [],
}
