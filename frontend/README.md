# Website and console

React + TypeScript + Vite + Tailwind. Data comes from the backend API, and live updates
arrive over Server-Sent Events (`/api/events`).

- `/`: public product page (the product name is `PRODUCT_NAME` in `src/components/Brand.tsx`)
- `/login`: sign-in. The session is an HttpOnly cookie set by the backend (`backend/auth.py`).
- `/app/...`: the console, signed-in users only: overview, live cameras, incidents, analytics, notifications,
  users (admins), account. Roles: admin, supervisor (handles incidents), viewer (read-only).

Static product page for Cloudflare Pages: `scripts/deploy-site.sh <console URL>` builds with
`VITE_CONSOLE_URL`, so sign-in links go to the console and the page shows the live-demo status
(`src/lib/site.ts`). See `docs/deploy.md`.

Accounts: the first backend start creates `ADMIN_EMAIL` / `ADMIN_PASSWORD` from `.env`. Add more with
`docker compose exec backend python manage.py create-user <email> "<name>" [--role manager]`.

## Run in development
Start the backend (and the rest of the stack) with Docker, then run the dashboard with hot reload:

    docker compose up -d
    cd frontend
    npm install
    npm run dev          # http://localhost:3000, /api is proxied to http://localhost:8000

Set `BACKEND_URL` to proxy to another backend.

## Check before committing
    npm run typecheck
    npm test
    npm run build

## In Docker
`docker compose up -d --build frontend` serves the built app with nginx on http://localhost:3000.
nginx also proxies `/api` to the backend, so the browser only ever talks to one origin.

## Structure
| Path | What's there |
|---|---|
| `src/api/` | Types (mirroring `docs/contracts.md`), fetch client, TanStack Query hooks |
| `src/lib/auth.tsx` | Signed-in user (`/auth/me`), login / logout, `RequireAuth` route guard |
| `src/lib/live.tsx` | Live connection: invalidates cached data on new incidents, reports and status changes; toasts for HIGH/CRITICAL |
| `src/lib/notifications.ts` | Per-browser alert settings (desktop notifications, sound) and read/unread state |
| `src/components/CameraFeed.tsx` | Live camera view (Motion-JPEG from `/api/cameras/<id>/stream`) |
| `src/lib/format.ts` | Formatting helpers and severity/status colours (tested in `format.test.ts`) |
| `src/components/` | Layout, incident table, shared UI pieces |
| `src/pages/` | Landing, Login, Overview, Cameras, Incidents (filters in the URL), Incident detail (evidence, AI report, status workflow), Analytics, Notifications, Users, Account |
| `public/screenshots/` | Console screenshots shown on the product page |

## Next steps
- Server-side read state for notifications (it's per browser now)
- Zone editor: draw zones on a camera frame and save them to the plugin
- Settings: supervisor emails, cooldown

## Chat on the product page

"Ask a question" (`src/components/Chat.tsx`) sends the conversation to `/ask`, a Cloudflare Pages Function
(`chat/ask.js`), so it works while the site device is off. The AI (Gemini) gets both codes of practice and
`chat/facts.js` with every question, and may only answer from them. Citations are made by code from the clause list.

- **When the product page changes**, change `chat/facts.js` too: it is all the chat knows about SiteSentry.
- **The clauses** (`chat/clauses.json`, not in git) come from the sitesentry-regs database:
  `docker exec regs-db-1 psql -U regs -d regs -Atc "select json_agg(json_build_object('document',document,'title',doc_title,'clause',clause,'heading',heading,'page',page,'content',content) order by id) from chunks where language='en'" > frontend/chat/clauses.json`
- **The key**: `npx wrangler pages secret put GEMINI_API_KEY --project-name edge-ai-safety`. Use a key from its own
  Google project: the free quota is per project, and SiteSentry's incident reports need theirs.
- **Limits**: 6 questions a minute per visitor. On the free quota about 15 a minute for everyone; above that the chat
  asks people to wait.
- **Try it locally**: put the key in `.dev.vars`, then `npx wrangler pages dev dist-site`.
