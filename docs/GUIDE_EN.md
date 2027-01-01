# EventScope user guide

[Project home and terms of use](../README_EN.md) · [中文版](GUIDE.md) · [Third-party notices](../THIRD_PARTY_NOTICES.md)

The interface and research reports are in Chinese. This guide pairs the on-screen labels with English instructions. Start with the offline example to see how a deal changes across filings.

## Start the app

Extract the entire ZIP. You need a browser and Python 3.9 or later with SQLite support. Python 3.12 is recommended. The app bundles its runtime dependencies. You can skip pip, Node.js and database setup.

On macOS, double-click `启动EventScope.command`. On Windows, double-click `启动EventScope.bat`. On Linux, or if your system blocks the launcher, open a terminal in the folder containing `run.py` and run the command for your system.

**macOS or Linux**

```sh
python3 -B -S -X utf8 run.py
```

**Windows PowerShell**

```powershell
py -3 -B -S -X utf8 run.py
```

If Windows cannot find `py`, try `python -B -S -X utf8 run.py` with a supported interpreter.

Keep the terminal open. If the browser does not open automatically, copy the full address from the terminal into your browser. **Keep the link private.** It contains a temporary session credential. After a restart, use the new link.

Closing the browser leaves the service and scheduled checks running. Press **Ctrl+C** in the terminal to stop them.

## Follow a fictional merger offline

![First launch showing both fictional companies](start.png)

1. Under **工作台** (Workbench), find Alto Systems. You can also search for `ALTO`. Open its Form 8-K with **查看公告** (View filing).
2. Select **发起研究** (Start research). The March 3 filing proposes $26 in cash per eligible share. Check which approvals are still outstanding.
3. Choose **加入跟踪** (Track event). Advance the simulated date with **下一披露日** (Next filing date), then choose **检查更新** (Check for updates).
4. Under **我的跟踪** (My tracked events), open the event. Choose **核对关联** (Compare filings) and review the evidence from both filings. Select **确认关联并研究** (Link and research) to add the filing to the timeline.
5. The April 10 filing extends the waiting period. Advance the clock and check for updates twice more. Notice how the May 15 shareholder vote still leaves regulatory review open. The June 2 filing confirms closing.

![Three reports on the timeline, with the closing filing awaiting confirmation](tracking.png)

The companies, prices and filings are fictional. The demo uses scripted responses and needs no API key. Its clock moves only forward. To replay from the beginning, stop the service and append `--data-dir ../eventscope-demo-new` to the launch command, using a fresh directory outside the project folder each time.

## Monitor real SEC filings without a model key

1. In **设置** (Settings), choose **在线 SEC** (Online SEC), enter your own valid contact email, select **仅查阅公告** (Browse only) and click **保存设置** (Save settings). EventScope includes your email in the request identifier sent to the SEC. See [EDGAR access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).
2. Open **公司监控** (Company monitor), enter tickers such as `AAPL, MSFT` or a ten-digit CIK, and select **添加公司** (Add companies). Choose **立即检查** (Check now). Checks are manual by default. To schedule them, select 15, 30 or 60 minutes and click **应用** (Apply).
3. Use **事件发现** (Event discovery) to search by date, company and form. Open the filing to read its main document and available exhibits. Monitoring, searching and reading filings make no model requests.

| View | What the filters cover |
| --- | --- |
| Company monitor | The most recent 30 US Eastern calendar days per company. Results are deduplicated by accession number. Tags filter across all available pages, with up to 50 filings per page. |
| Event discovery | Tags narrow only the current page and reset when you change pages. |

Select a tag to see why a filing matched. Rules use form types, item numbers, file names and descriptions. For example, Item 5.07 on Form 8-K flags a vote. Read the filing for the outcome. **待核** means the classification needs review. A filing without a tag may still matter.

Check **上次成功** (Last successful check) before relying on the list. Incomplete refreshes can leave cached entries visible. A complete refresh replaces that company's list. If results seem sparse, search by ticker or CIK and check the original SEC filing. Publication delays and incomplete data can hide an event.

The reader supports individual HTML and plain-text documents. Consult the SEC index for XML, scans, binary attachments, full submission files and complex tables. Verify figures, units and deal terms against the originals. The live workspace does not provide real-time prices.

## Generate a report with your own provider

**One confirmation can authorize several model requests.** The defaults are 20 requests per operation and 100 per local calendar day. These limits count requests, including tests, failures and retries. Your provider determines the cost. Low limits can leave a report incomplete.

1. In **设置**, choose **在线 SEC** and **启用模型研究** (Enable model research). Select DeepSeek, OpenAI or a compatible service. A custom provider needs a public HTTPS base URL, Chat Completions support and Bearer authentication. Local and private network addresses are unsupported.
2. Choose a model your account can use. Verify the destination, enter the key, adjust the limits and save. Saving sends no model request. **测试连接** (Test connection) sends one potentially billable request after confirmation.
3. Open a filing. Choose **发起研究** for automatic document selection. When **选择研究文件** (Select research documents) is available, you can choose individual files. Tick the main document explicitly if you want to include it.
4. Review the destination and limits before confirming. A request may include filing text, exhibits, your questions and relevant research history. Personalized analysis can also send your preferences. Only submit information you can share with the provider.
5. In **研究中心** (Research center), review citations, unread materials, reviewer comments and author responses. The quote check tests whether an excerpt appears in the cited paragraph. Read the surrounding text to verify the interpretation. Save your own conclusion and track the event if useful.

New filings appear as candidates. **核对关联** and **确认关联并研究** each require a separate confirmation for potentially billable work. The second operation may revisit ongoing questions. Adding an older filing can rebuild later reports in date order. You can open previous versions from the revised report. **按本期材料补查** (Recheck using this period's materials) requires separate approval.

![First scripted report with references to the simulated filing](report.png)

## Keep your workspace private

- The service listens on `127.0.0.1` and selects a free port. Keep it on your computer. Use `--no-browser` to print the launch link without opening a tab or `--port 8765` to set a port.
- The key stays in the running service's memory. Switching to browse-only or offline mode clears it. Changing the provider, endpoint or model requires reentry. Restarting an online workspace restores browse-only mode and keeps saved reports.
- The default `.eventscope` folder in your home directory holds your SEC contact email, settings, cache, watchlists, research history, preferences and request counts. Online and offline records are separate. EventScope does not encrypt this folder. Stop the service before making a backup.
- Keep your data folder, session links, keys and identifying screenshots out of public repositories and issue reports.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| SEC requests fail | Check your network, contact email and system certificates. Wait before retrying if the SEC limits requests. |
| A candidate disappears or confirmation expires | Refresh and compare the latest source again. A missing listing alone cannot establish withdrawal. Another tab may also have changed the record. |
| Research times out or hits a limit | Closing the tab cannot recall sent requests. Check saved results, local request counts and provider billing before retrying. Wait for any pending operation to finish. |
| An unfinished report cannot resume | Restore the same provider, endpoint and model, check permissions and save a valid key. Open the original event, choose **继续未完成研究** (Resume research) and confirm. Completed work is preserved. |
| A different tab has changed a note | Copy your unsaved draft before refreshing. Review the newest version before saving again. |

EventScope helps you read filings. It cannot execute trades. Verify the parties, dates, consideration and conditions in the source documents before relying on any report.

## Run the offline checks

From the folder containing `run.py`, run the following command. On Windows, replace `python3` with `py -3`.

```sh
python3 -B -S -X utf8 -m unittest discover -s tests
```

The tests use temporary workspaces and simulated SEC and provider responses. They cover startup, monitoring, duplicate filings, attachment selection, timeline updates, restarts, confirmations and request limits. Live provider availability and model quality are outside their scope.

For optional browser checks on macOS or Linux, use `node tests/browser.cjs` with Node.js, Playwright and Chrome installed. The browser checks exercise the offline workflow, conflicts between tabs, restart behavior and usage counters after failures. Neither suite needs a real API key.

## Report an issue

Include the operating system, Python version, workspace mode and steps to reproduce the issue. Use the fictional demo if possible. Remove keys, email addresses, session links, personal paths, research notes and sensitive screenshots before posting. Keep your data directory private.
