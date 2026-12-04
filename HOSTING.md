# Hosting and deployment map

Updated December 3, 2026. Push production updates to `main`.

| App | Frontend | Django API | Database |
| --- | --- | --- | --- |
| Brett Nelson Insurance | Netlify project `brettnelson`: https://brettnelson.netlify.app | None | None |
| Ceremonial Artifex Tea Scheduler | Cloudflare Pages project `ceremonial-artifex`: https://ceremonial-artifex.pages.dev | Render service `ceremonial-artifex-tea-api`: https://schedappbe.onrender.com | Neon project `ceremonial-artifex-tea-postgres` (project ID `damp-pond-09271108`) |
| Imaginarium Tattoo Scheduler Demo | Netlify project `imaginarium-studio-demo`: https://imaginarium-studio-demo.netlify.app | Render service `imaginarium-tattoo-demo-api`: https://imaginarium-demo-api.onrender.com | Disposable SQLite file on the Render service; not Neon |

## Render organization

Workspace: **CamCanHelp Apps**.

- **Ceremonial Artifex - Tea Scheduler**, environment **Production**: tea API.
- **Imaginarium - Tattoo Scheduler Demo**, environment **Demo**: tattoo demo API.

Service labels and public hostnames differ intentionally. Existing URLs remain valid.
The tattoo demo is not a persistent production studio database.

## Git repositories

- Insurance frontend: `Cameron8325/brettport`.
- Tea frontend: `Cameron8325/SchedAppFE`; backend: `Cameron8325/SchedAppBE`.
- Tattoo frontend: `Cameron8325/TattooAppFE`; backend: `Cameron8325/TattooAppointmentAppBE`.

All five use `main` for deployment. Frontend hosts build and publish commits automatically;
Render APIs use **On Commit** auto-deploy. Database contents are not replaced by Git pushes.
The tattoo demo's temporary SQLite data can reset when its service restarts or redeploys.

The older Cloudflare Worker named `schedappfe` is separate from the active Pages app
and had no active routes during this audit.
