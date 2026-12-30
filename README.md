# jwnf-resources-data
Public Forest Service resource listings for JWNF-TAI.ORG

## Independent GitHub workflow — staging only

**Do not merge until both USFS listing sections pass a GitHub-hosted dry run and the public site can read back a GitHub-published feed.** The existing ChatGPT scheduled refresh remains active during this staging period.

- `refresh_resources.py` collects the official JWNF alerts and projects listings and details. It checks linked orders, dates, scope, source URLs, and conflicting/empty results; on failure it preserves previous records and their verified time. It does not research public comments.
- `test_refresh_resources.py` contains regression fixtures for parsing and failure preservation.
- `.github/workflows/refresh-resources.yml` tests the script, runs a dry run on the `resource-autonomy` branch, and is designed to publish only on `main` at 08:07 Pacific daily or by authorized manual dispatch. A concurrent write causes the publication to fail rather than force-update the branch.

### 2026-12-30 staging outcome

- 15/15 tests passed locally and on GitHub.
- [Run 1](https://github.com/clark-na/jwnf-resources-data/actions/runs/52775149231) exposed a dependency incompatibility on ubuntu-latest.
- [Run 2](https://github.com/clark-na/jwnf-resources-data/actions/runs/52775575155) used Ubuntu 24.04 successfully, but both official USFS listing requests returned HTTP 403 Forbidden. The dry run preserved the previous feed. The source parsers have not yet been validated on a complete live GitHub-hosted scrape.
- No change to `main`, the live feed, cPanel, or the existing ChatGPT schedule was made.
- Next step: request a documented public machine-readable source or explicit automated access guidance from USFS. Do not attempt to circumvent access controls. Re-test the GitHub runner, validate publication/read-back against the public website, then disable the redundant ChatGPT task.
