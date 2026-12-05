/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./templates/landing.html",
    "./templates/free_real_estate_crm.html",
    "./templates/follow_up_boss_alternative.html",
    "./templates/wise_agent_alternative.html",
    "./templates/kvcore_alternative.html",
    "./templates/modals/contact_us_modal.html",
    "./templates/components/public_head.html",
    "./templates/components/public_assets.html"
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ["DM Sans", "system-ui", "sans-serif"]
      },
      colors: {
        brand: {
          50: "#f0f4f8",
          100: "#d9e2ec",
          200: "#bcccdc",
          300: "#9fb3c8",
          400: "#829ab1",
          500: "#627d98",
          600: "#486581",
          700: "#334e68",
          800: "#243b53",
          900: "#102a43"
        },
        accent: {
          50: "#fff7ed",
          100: "#ffedd5",
          200: "#fed7aa",
          300: "#fdba74",
          400: "#fb923c",
          500: "#f97316",
          600: "#ea580c",
          700: "#c2410c"
        },
        warm: {
          50: "#fefce8",
          100: "#fef9c3",
          200: "#fef08a",
          300: "#fde047",
          400: "#facc15",
          500: "#eab308"
        }
      }
    }
  },
  safelist: [
    "from-green-600",
    "to-green-700",
    "from-accent-500",
    "to-accent-600",
    "hover:from-accent-600",
    "hover:to-accent-700",
    "scale-95",
    "scale-100",
    "opacity-100",
    "animate-spin"
  ],
  plugins: []
};
