// npx tailwindcss@3.4.17 -c tailwind.config.cjs -o static/css/utilities.css --minify
module.exports = {
    content: ["./templates/**/*.html", "./django_school_management/*/templates/**/*.html", "./static/js/ecole-ui.js"],
    corePlugins: { preflight: false },
    theme: {
      extend: {
        fontFamily: {
          sans: ['Nunito', 'ui-sans-serif', 'system-ui', '-apple-system', 'sans-serif'],
          display: ['"Baloo 2"', 'Nunito', 'ui-sans-serif', 'system-ui', 'sans-serif'],
        },
        colors: {
          ecole: {
            navy: '#061B44',
            'navy-light': '#0A2463',
            'navy-dark': '#041230',
            'navy-gold': '#F59E0B',
            royal: '#1D63ED',
            'royal-hover': '#154EC2',
            emerald: '#059669',
            'emerald-light': '#10B981',
            'emerald-soft': '#ECFDF5',
            gold: '#D97706',
            'gold-light': '#F59E0B',
            'gold-soft': '#FEF3C7',
            cream: '#F3F6FB',
          }
        },
        boxShadow: {
          'soft': '0 2px 12px -2px rgba(6, 27, 68, 0.06)',
          'elevated': '0 14px 36px -6px rgba(6, 27, 68, 0.14)',
        }
      }
    }
  }
