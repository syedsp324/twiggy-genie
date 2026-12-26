# Deploying Twiggy Genie (Render + Neon)

1. Push this repo to GitHub (public).
2. Render dashboard -> New -> Blueprint -> pick the repo. It reads `render.yaml`.
3. When asked, fill the three secrets: `DATABASE_URL` (Neon connection string), `LLM_API_KEY` (Gemini), `GROQ_API_KEY`.
   `CONFIRMATION_SECRET` is generated for you. Do not change it after launch (it signs confirmation ids).
4. Wait for the deploy to go green, then check it from your own machine:

       cd server
       python scripts/smoke_live.py https://YOUR-APP.onrender.com

   Every line must say PASS. This is what a hidden test does.
5. Put the URL in the README ("Live demo") and in the hackathon submission form.

Plans: Render's free plan sleeps after ~15 minutes idle, and a request that arrives while it sleeps can time out.
Use the paid starter plan (set in render.yaml) for the evaluation window, or keep a free instance awake with an uptime pinger on `/api/health`.
