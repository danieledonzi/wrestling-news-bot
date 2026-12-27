# Editorial Governance & Exception Management

Owner authorization 2026-12-27. No EKB, publishing or editorial policy changes.

- Daily diagnostic bundle: use existing noon launcher with --collect-only, preserving artifacts and daily notes while never reading SMTP configuration or sending mail.
- Event calendar: use versioned special-event calendar report with --collect-only, retaining schedule/dry-run without separate email; production reconciliation remains unchanged.
- Weekly report: existing ChatGPT weekly review task rescheduled Monday 12 Europe/Rome, combining civil-week canonical evidence, review history, EKB/ECM effectiveness, costs, upcoming PLE/PPV calendar and public competitive comparison; produces one PDF to owner. External evidence unavailable is explicitly N/D. No new Gemini calls.
- Critical notifications: watchdog detectors unchanged. Already-thresholded WordPress outage, stale newsroom, inactive timer, disk and report assurance/contract/identity alerts are immediate; other detected issues are retained but must persist for 75 minutes before email. Restore-only events are recorded without a separate mail. Existing six-hour critical repeat behavior retained; all observations stay available for weekly review.
- Dot: exact sender info@openwrestlingtv.com, prefix OWTV - ALERT operativo; read-only investigation, explicit test messages ignored as incidents.
- Deploy: back up user crontab, use versioned collectors, copy watchdog after review/tests, inspect live cron, timer and report state. Rollback is restoration of backed-up cron and watchdog, and prior weekly schedule if needed. No production editorial state rewrite.
- Verify delivery of first scheduled weekly PDF and actual Gmail webhook run independently of successful configuration. Do not equate SMTP success with trigger execution.
