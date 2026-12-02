# Monthly static website publication

## One-time activation

After the validation pull request is green and merged:

1. In this repository open **Settings → Pages → Build and deployment**.
2. Set **Source** to **GitHub Actions**. This prevents the old branch-based builder from publishing a competing, browser-fetching version.
3. Open **Actions → Monthly website publication → Run workflow**, select `master`, and leave **publish** enabled for the first static deployment.

No additional token is required. The workflow uses the repository's automatically provided `GITHUB_TOKEN`. It does not read or change the Overleaf token, the CV automation repository, or the Google Sheet.

## Schedule

The workflow publishes at the beginning of every month, with independent fallback runs if GitHub drops an event or a temporary outage blocks a build:

| Run | UTC | Montréal (standard / daylight time) |
| --- | --- | --- |
| Primary: 1st of every month | 13:17 | 08:17 / 09:17 |
| Same-day fallback: 1st | 19:43 | 14:43 / 15:43 |
| Next-day fallback: 2nd | 15:43 | 10:43 / 11:43 |

All three runs rebuild, validate, and publish, even if an earlier run succeeded. Publication follows the successful build and tests; GitHub schedules are best-effort, not exact-time delivery guarantees.

Changes to the publication workflow, `sitemap.xml`, or `files/HHA_CV.pdf` on `master` also trigger a validated deployment. This publishes workflow/sitemap fixes and the CV automation's new English PDF immediately after checks pass. Other source changes wait for the next monthly build unless the owner manually runs the workflow. Pull requests run the build and checks but can never deploy. A manual run with `publish` unchecked is a dry run.

GitHub can disable scheduled workflows in a public repository after 60 days without repository activity. Spreadsheet edits are not repository activity. If disabled, re-enable this workflow from Actions. This workflow does not create artificial keep-alive commits.

## Build-time data flow

Google Sheet → validated Python rendering → existing Jekyll layout → complete static HTML → browser smoke tests → GitHub Pages artifact.

The action reads the existing `homepage`, `news`, `publications`, `grants`, `HQPs`, `teaching`, and `software` tabs once per build. It never scrapes the already published website as a data source.

`site.py prepare` replaces only the data-driven sections in the runner's temporary checkout and removes their browser-time Sheets scripts. It does not commit generated pages or rewrite the source repository. The original layouts, CSS, images, PDF files, page URLs, and manual text remain in the source. This lets the conversion preserve the existing design without replacing all the site's templates in one migration.

The published pages contain the finished content, including News and Publications. Visitors do not need JavaScript or access to Google Sheets to read that content. The theme may still use JavaScript for its mobile navigation; that is unrelated to data fetching.

## Content rules preserved

- Homepage prose is joined from the exact `homepage` text/link fragments, including meaningful spaces. It is not summarized or inferred from CV metadata.
- Institution links remain clickable in the biography/background. The position headline remains plain text, per the owner's preference.
- Projects respect the live `grants.in_website` checkbox. Neither aggregate funding totals nor individual amounts are displayed.
- Students display the supervision `period` from `HQPs` next to each name (or the year if no period is supplied). Current students precede alumni, and PhD students precede master's and bachelor's students within each section. Within each degree, current students use descending start year and alumni descending completion year, then start year and name. Awards and profile links are retained.
- Software contains only `Libraries & Tools` and `Datasets`, respects `in_website` and `sort_order`, and does not resurrect deleted rows.
- Talks and Academic do not reappear in the main menu or as their former page routes.
- CV generation and the website's existing PDF CV download are unchanged. This workflow does not compile or refresh that PDF.

## Safety gates

The workflow refuses to publish on a failed download, HTML/login response, malformed/missing headers, invalid visibility flag, spreadsheet formula error, missing required homepage section, duplicate homepage section/order, unsafe link, empty public section, lost records, missing existing assets, inconsistent navigation, or browser-time Sheets code remaining in the finished pages.

All source sections are prepared before writing any of them. All publication jobs depend on successful generation, Jekyll compilation, content checks, and browser tests. A failed build does not upload a replacement for deployment, so the previous live site remains in place. A deliberately emptied public section needs a reviewed code/configuration change instead of silently replacing a working page with nothing.

Validation checks URL syntax and the preserved homepage links, not the continued availability of every external university, publication, or software server.

The sitemap lists the six main pages and five public PDFs identified in Search Console: the CV, PhD defense slides, bachelor thesis, AAAI 2026 poster, and ECAI 2025 poster. Validation requires each listed PDF to exist in the finished site. Links to this site's standard HTTP origin are rendered directly as HTTPS; external URLs remain unchanged. Sitemap inclusion is a discovery and canonical hint, not a guarantee that Google will index a document. For the CV's duplicate status, inspect Google's selected canonical before changing redirects or removing copies.

Each successful build records counts and a timestamp in `/website-build.json`. Raw spreadsheet CSVs, internal tracker fields, build scripts, and the full validation report are not placed on the public website. The workflow retains a separate validation artifact with reports and desktop/mobile screenshots for 35 days, and its deployable site artifact for 7 days.

Both artifact names include the workflow run ID and build attempt number. Rebuilding the same run therefore cannot create another archive with the same name. The build passes its exact Pages artifact name to the deployment job as a job output. A deploy-only retry reuses that output from the successful build, rather than looking for an archive from the new deployment attempt.

## Tests and debugging

GitHub's `ubuntu-24.04` runner supplies the system libraries for Chromium. CI
downloads the browser matching the pinned Playwright version without running
`apt` inside the bounded retry. This avoids a timed-out dependency installer
leaving a package-manager lock behind. The full browser suite still must pass
before deployment; a runner missing a required library will fail validation.

```sh
python -m pip install -r _automation/requirements.txt
python -m unittest discover -s _automation -p 'test_*.py' -v
python _automation/site.py prepare
# Build the site with Jekyll into _site, then:
python _automation/site.py verify
python -m playwright install chromium
python _automation/browser_check.py
```

Run `prepare` only in a disposable checkout: it intentionally changes local page files for compilation. GitHub Actions provides that disposable checkout automatically.

If a scheduled run fails, inspect its first failing step and validation artifact. A transient deployment failure can be retried with **Re-run failed jobs** while its tested artifact is retained. After seven days, start a new run to rebuild an unexpired artifact. **Re-run all jobs** is also safe: it builds and deploys a uniquely named new artifact. Runs created before this fix still use their original workflow; start a new run instead of retrying an old run with duplicate archives.

If source/Sheet data needs fixing, fix it and start a new run. Do not bypass validation to force publication. Source changes can be reverted with an ordinary Git revert; restoring old source alone does not restore previous Sheet values, which have their own Google Sheets version history.
