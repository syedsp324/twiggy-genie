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

Plans: The Render free plan sleeps after 15 minutes without inbound traffic.
Use UptimeRobot Free to ping /health every 5 minutes.
A request after sleeping can take about one minute to wake up.
