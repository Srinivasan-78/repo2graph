# Cloudflare Pages: srinidevops.com/repo2graph/

`docs/index.html` is the landing page. It is its own Cloudflare Pages project, `repo2graph`, served at
srinidevops.com/repo2graph/ by the `srinidevops-router` Worker. Project settings:

| Setting | Value |
|---|---|
| Production branch | `main` |
| Build command | `mkdir -p dist/repo2graph && cp -R docs/index.html docs/images docs/fonts docs/favicon.png dist/repo2graph/ && cp cloudflare/_redirects cloudflare/_headers dist/` |
| Output directory | `dist` |

Only the page and its assets are copied: the `docs/*.md` files stay GitHub-rendered. The files sit under
`dist/repo2graph/` so paths match the live URL and every preview (`<branch>.repo2graph.pages.dev/repo2graph/`).
Rollback: Cloudflare dashboard > Workers & Pages > repo2graph > Deployments > Rollback.
