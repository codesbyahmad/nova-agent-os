# N.O.V.A. Agent OS — iPhone Spoke Setup (AssistiveTouch + Share Sheet)

Because iOS sandboxes third-party apps from drawing floating overlays over WhatsApp, N.O.V.A. pairs **Apple AssistiveTouch** (your floating multi-button orb for Home, Volume, and Live Captions) with an **iOS Share Sheet Shortcut** connected to your Neural Hub.

## Prerequisites
1. Deploy `hub/` to Render (using `hub/render.yaml`) and set `GEMINI_API_KEY` in the Render dashboard.
2. Note your Hub endpoint URL:
   `https://<your-render-service>.onrender.com/api/decode?response_format=text`

## Step 1: Create the "N.O.V.A. Decode" Share Sheet Shortcut
1. Open the **Shortcuts** app on your iPhone and tap **`+`** (top right).
2. Name the shortcut **N.O.V.A. Decode**.
3. Tap the **Info (`i`)** icon at the bottom → toggle **Show in Share Sheet** **ON**.
4. Tap **Receive Any input** → deselect all except **Media** and **Files** → tap **Done**.
5. Add action **Get Contents of URL**:
   - **URL:** `https://<your-render-service>.onrender.com/api/decode?response_format=text`
   - **Method:** `POST`
   - **Headers:** *(Optional)* `Authorization` = `Bearer <YOUR_NOVA_ACCESS_TOKEN>`
   - **Request Body:** `Form`
     - Add Field → **File** → Key: `file` → Value: `Shortcut Input`
     - Add Field → **Text** → Key: `platform` → Value: `ios`
6. Add action **Show Result** and set its input to **Contents of URL**.

## Step 2: Enable the Floating AssistiveTouch Orb
1. Open **Settings → Accessibility → Touch → AssistiveTouch** and toggle it **ON**.
2. Tap **Customize Top Level Menu** to keep **Home**, **Volume Up**, **Volume Down**, **Custom Gestures**, and **Live Captions** in your floating orb.
3. Under **Custom Actions**, set **Double-Tap** or **Long Press** to trigger **Live Captions** for real-time speech.

## Daily Usage on WhatsApp
1. Press and hold any incoming Urdu/English voice note in WhatsApp.
2. Tap **Forward** → tap the **Share** icon (bottom right).
3. Select **N.O.V.A. Decode** from the Share Sheet.
4. Within ~2 seconds (after any initial cloud wake-up), an on-screen popup displays the **Roman Urdu Transcript**, **Aasan Khulasa**, and any **Linked Memory** from your laptop or Android.