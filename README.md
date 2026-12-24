# Lab Desk

**Gets messy files from lab machines into clean records, with a person approving every change.**

Live: https://d3pyc6pyta1am5.cloudfront.net (opens a private practice lab, no account needed)

1. Drop in a CSV from a lab machine.
2. Column names and words it doesn't know become questions. An AI model fills in its best guesses, and you correct them.
3. Your answers are remembered for that machine, so its next file needs no questions and no AI.
4. When a file contradicts itself, such as one sample with two results, you choose which line is right.
5. Every change waits for approval. Nothing is saved before that.

![Checking one file: choices first, then changes to approve](docs/check.png)

It is a small independent project. It isn't connected to Scispot, and all samples are made up.

## How it works

```
browser -> S3 -> Lambda -> RabbitMQ "files" -> Lambda -> questions or suggestions in DynamoDB
person approves -> API Lambda -> DynamoDB -> stream -> Lambda -> RabbitMQ "index" -> Lambda -> OpenSearch
```

React and Next.js (static files on CloudFront), Python on Lambda, OpenTofu for everything on AWS. OpenSearch is Amazon's version of Elasticsearch.

- **DynamoDB is the truth, OpenSearch is a copy.** An approval, the new record and its log entry are one transaction. Search catches up a few seconds later.
- **You approve what you saw.** An approval carries the version of the record on your screen. If the record changed since, nothing is saved and you look again.
- **Messages can arrive twice.** Suggestions have ids made from the file and sample, and search ignores older versions, so a repeat changes nothing.
- **Failures don't get lost.** A failed message waits 20 seconds and is tried 5 times, then set aside. Search messages go back in line every 10 minutes. A file that never got read is shown as failed after 4 minutes.
- **Rules first, AI for the leftovers.** Code does numbers, units and dates. The AI only sees unknown names and up to 12 example values per unknown column, only suggests, and is never asked to produce a number.
- **It doesn't guess units.** An unknown unit is refused and a missing one is asked.

## Tests

```bash
uv run pytest                      # rules, races, redelivery, sign-in, limits
cd web && npx vitest run           # 1,000 sets of made up files: varied, never the same
uv run python scripts/live_check.py    # the real AWS services, end to end
node scripts/browser_check.mjs <url>   # the live site, on a computer and a phone screen
```

The queue and search tests need RabbitMQ and OpenSearch running locally, and are skipped otherwise.

**AI suggestions:** in one run on 40 made up files, 0 of 599 were wrong and 18 were left blank for the person. I wrote the odd names myself, so real machines will be harder. Run it with `scripts/eval_ai.py`.

## Not done

- No accounts: a lab belongs to one browser and is deleted after about a week.
- CSV and text only, up to 300 lines and 1 MB. No Excel files, and no direct connection to a machine.
- One RabbitMQ server and one search server, so no failover. No alarms yet.
- RabbitMQ has a public address, protected by TLS and a long password. A private network would be better, and costs about $32 a month more.

## Deploy

```bash
./scripts/build.sh && cd infra && tofu apply && cd .. && ./scripts/deploy_site.sh
```

About $4.20 a day while it runs, mostly RabbitMQ. `tofu destroy` removes everything.
