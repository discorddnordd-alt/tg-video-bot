# Deploying the bot to Oracle Cloud (always free)

The bot needs a small always-on server. Oracle Cloud's "Always Free" tier gives you one free VM forever — no credit card charge.

## Step 1 — Create the Oracle account (~10 min)

1. Go to https://www.oracle.com/cloud/free/ and click **Start for free**
2. Fill in email, country (Algeria), and a password. Verify your email.
3. Oracle may ask for a **credit/debit card for identity verification** — it is NOT charged for Always Free resources. This is normal.
4. Once logged in, you'll land on the **Oracle Cloud console**.

## Step 2 — Create the free VM

1. Open the menu (☰) → **Compute** → **Instances** → **Create instance**
2. Set these values:
   - **Name**: `tg-bot` (anything)
   - **Image**: Ubuntu 24.04 (or 22.04)
   - **Shape**: click "Change shape" → choose **VM.Standard.E2.1.Micro** (the free one — says "Always Free Eligible")
     - If Micro isn't available in your region, try **Ampere** → **VM.Standard.A1.Flex** with 1 OCPU / 6 GB RAM (also Always Free)
3. **Add SSH keys**: choose "Generate a key pair for me" → download the **private key** `.key` file → keep it safe
   - (Or paste a public key I give you — ask me and I'll generate one)
4. **Create** → wait ~1 minute → note the **Public IP address** shown on the instance page.

## Step 3 — Send me the connection details

Send me:
- The **Public IP** of the VM
- The **private key file** you downloaded (put it in `C:\Users\Haythem\` or tell me where it is)
- The **username** (usually `ubuntu` for Ubuntu images)

I'll handle everything else: upload the bot, install it, and make it auto-restart.

## After deployment

- Bot runs 24/7, restarts automatically if it crashes or the VM reboots.
- Stop the local copy on your PC first (two copies can't run at once — Telegram allows only one poller).
