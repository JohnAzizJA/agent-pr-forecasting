# Frontend

The web app: React and TypeScript, built with Vite. The package manager is npm, and `package-lock.json`
is committed. Use npm only, never yarn or pnpm.

## Run

Needs Node.js 20.19 or newer (22.12+ on the 22 line), as `engines` in `package.json` says; check with
`node --version`. Start the backend first (see `app/backend/README.md`), then, from this folder:

```
npm install
npm run dev
```

Open http://localhost:5173. The header shows "Backend ok" when the backend answers its health endpoint.

`npm run build` type-checks the code and builds it into `dist/`, which is gitignored.

## How it is built

- The backend serves every endpoint under `/api`, for example `/api/health`. In development, Vite
  forwards `/api` calls unchanged to the backend at `http://localhost:8000` (set in `vite.config.ts`), so
  the browser only talks to the frontend.
- `src/api.ts` has every call to the backend.
- `src/components/Layout.tsx` is the frame every page shares: a header with the backend status.
- `src/pages/RepositoryPicker.tsx` (`/`): type a repository as `owner/name` and open it.
- `src/pages/RepositoryPage.tsx` (`/repos/:owner/:name`): the repository's page, empty for now. Each view
  story adds its section here.
