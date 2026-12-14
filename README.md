# ModernWappPressPro — WordPress & WooCommerce to Android App Builder

Commercial-grade React Native (Expo SDK 58, Pure JavaScript) mobile builder paired with a Pure Python APK compiler backend.

## Folder Structure

- `ModernWappPressPro/Frontend/src/` — Pure JavaScript (`.js` / `.jsx`) Expo Router application (`app/`, `components/`, `constants/`, `hooks/`, `services/`, `utils/`).
- `ModernWappPressPro/Backend/` — Pure Python 3 HTTP server (`server.py`), Android APK compiler (`apk_builder.py`), WordPress/WooCommerce site prober (`site_probe.py`), native Android Gradle template (`android_template/`), `Dockerfile`, and `render.yaml`.

---

## 1. Windows VS Code PowerShell Installation

### A. Frontend (`ModernWappPressPro\Frontend`)

Open VS Code PowerShell in `ModernWappPressPro\Frontend` and run commands sequentially:

```powershell
# 1. Verify Node.js 20+ and npm
node -v
npm -v

# 2. Initialize or install Expo SDK 58.1.3 core
npm install expo@58.1.3

# 3. Install Expo-compatible native modules (automatically resolves SDK 58 peer versions)
npx expo install expo-router react-native-safe-area-context react-native-screens expo-linking expo-constants expo-status-bar @expo/vector-icons react-native-webview @react-native-async-storage/async-storage expo-file-system expo-intent-launcher expo-image-picker expo-sharing

# 4. Clear Metro cache and launch Expo dev server
npx expo start -c
```

### B. Backend (`ModernWappPressPro\Backend`)

Open a second VS Code PowerShell terminal in `ModernWappPressPro\Backend`:

```powershell
# 1. Verify Python 3.11+
python --version

# 2. (Optional) Create & activate virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install dependencies (pure Python standard library, verifies clean setup)
pip install -r requirements.txt

# 4. Start the pure Python server on port 10000
python server.py
```

---

## 2. Cloud Hosting on Render.com (100% Free Plan)

1. Push `ModernWappPressPro/Backend` to a GitHub repository (or deploy the repo root and set **Root Directory** to `Backend`).
2. Sign in to **render.com** -> click **New +** -> **Web Service**.
3. Connect your repository and configure:
   - **Root Directory**: `ModernWappPressPro/Backend` (or `Backend`)
   - **Runtime / Language**: `Docker` (Render reads `Dockerfile` with OpenJDK 17, Android SDK 34, Gradle 8.7, and Python 3.11)
   - **Instance Type**: **Free** (`$0/month` — no credit card required)
   - **Health Check Path**: `/api/health`
4. Click **Deploy Web Service**. Once live, copy the generated URL at the top of your Render dashboard (example: `https://wapppress-apk-backend.onrender.com`).
5. Paste that URL into:
   `ModernWappPressPro/Frontend/src/constants/config.js` -> `DEFAULT_BACKEND_URL`
   (You can also update and test it live inside the app under the **Backend** tab.)
