// Tailwind compiles to one static stylesheet at build time (client/static/tailwind.css).
// Every class name that appears in these files is kept; nothing else is generated.
// The default theme is used, matching the Play CDN runtime this replaced.
/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
    "../client/templates/**/*.html",
  ],
  theme: { extend: {} },
  plugins: [],
};
