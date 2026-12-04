# Scorbit Brand Assets

Scorbit's official logo and icon files are proprietary trademarks (`© 2026 Spinner Systems, Inc., all rights reserved`) and are excluded from this repository under Scorbit's Developer Terms of Use.

To display the official Scorbit icon and logo inside Home Assistant (**Settings → Devices & Services**):

1. Open the **Scorbit Console** (`https://console.scorbit.io`).
2. Under **Account settings → Developer → Media and branding**, download the official brand kit.
3. Place the unmodified files into this directory (`/config/custom_components/scorbit/brand/`):
   - `icon.png` (256×256 px, 1:1 square)
   - `logo.png` (256 px minimum height, unmodified horizontal lockup)
   - `icon@2x.png` (512×512 px, 1:1 square)
   - `logo@2x.png` (512 px minimum height, unmodified horizontal lockup)
   - `dark_icon.png` (256×256 px, 1:1 square)
   - `dark_logo.png` (256 px minimum height, unmodified horizontal lockup)
   - `dark_icon@2x.png` (512×512 px, 1:1 square)
   - `dark_logo@2x.png` (512 px minimum height, unmodified horizontal lockup)
4. Restart Home Assistant.
