/** Colours are CSS variables holding space-separated RGB channels, so Tailwind opacity utilities work and one file retunes the theme. */
const c = (name) => `rgb(var(--${name}) / <alpha-value>)`;
export default {
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      colors: {
        bg: c('bg'), surface: c('surface'), surface2: c('surface2'),
        line: c('line'), 'line-strong': c('line-strong'),
        ink: c('ink'), ink2: c('ink2'), ink3: c('ink3'),
        accent: c('accent'), 'accent-ink': c('accent-ink'),
        mint: c('mint'), amber: c('amber'), rose: c('rose'),
        zone: c('zone'),
      },
      fontFamily: {
        display: ['"Space Grotesk Variable"', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        sans: ['"Inter Variable"', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      maxWidth: { prose70: '70ch' },
    },
  },
  plugins: [],
};
