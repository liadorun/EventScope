![EventScope · Follow US filings from signing to close](docs/cover-en.svg)

[简体中文](README.md) · **English**　｜　[Use cases](#use-cases) · [Quick start](#quick-start) · [User guide](docs/GUIDE_EN.md) · [Costs and privacy](#costs-and-privacy) · [Terms of use](#terms-of-use)

**EventScope is a local workspace for researching US special situations.** If you follow mergers, spin-offs or tender offers, you can use it to read public filings from the US Securities and Exchange Commission (SEC) and follow a transaction from its first announcement to its outcome.

An acquisition can take months. The original agreement sets out the price and closing conditions. Regulatory updates, votes and closing arrangements arrive in separate filings. By the next update, you may have to dig through several old documents just to find the clause you flagged and remember what was still open.

**Find filings by company and keep your research together by event.** Reading filings and scheduling checks require no model key. When a document deserves a closer look, you can use your own API key to generate a Chinese report. Keep the source references, your conclusions and open questions with the transaction.

![Offline workspace with two companies on the watchlist and four reports on one fictional merger](docs/workbench.png)

*The offline demo uses fictional companies, filings and prices, with scripted research responses. The interface and reports are in Chinese. The [English guide](docs/GUIDE_EN.md) explains the on-screen labels.*

## Use cases

### Choose which filings to read each day

Add tickers to **公司监控** to see new filings in one place, without looking up each company separately. If you follow spin-offs, filter for **分拆线索** and select a tag to see why a filing matched. Open the source to check the terms.

In the offline example, Birk Robotics plans to spin off its industrial vision business. Its board has yet to set the record date or distribution ratio. Those are two details to look for in an amended filing.

### Trace important terms back to the source

For a tender offer, you might want to verify the price per share, expiration time and minimum number of shares the bidder requires. Select the filing and relevant exhibits for research. In **研究中心**, follow numbered references in the Chinese report to the source paragraphs.

For example, a report might say that the offer can be extended. Check the original clause to see whether the bidder reserved the right to extend the offer or announced a new deadline. Open **协作与审稿** to inspect the model's review comments, the writer's responses and the quotation checks before saving your own conclusion in **个人结论**.

### Pick up the same question weeks later

Track the offer and add “Has the bidder announced a new deadline?” to **持续关注问题**. When you select **检查更新**, new filings from the company appear as candidates. You can dismiss an unrelated operating update or research another transaction separately. For an amendment to the offer, read the source and check its connection to the original filing before adding it to the timeline.

When you authorize research on the new filing, the app revisits your saved questions. If the deadline changes, compare the two reports to find the original date, the new date and the source of the change. Online comparison and follow-up research each require confirmation. Revisiting questions may use additional model requests.

## Quick start

1. Choose **Code → Download ZIP** on the repository page. Extract the entire archive and open the folder containing `run.py`.
2. Use Python 3.9 or later with SQLite support. We recommend Python 3.12. Runtime dependencies are included.
3. On macOS, double-click `启动EventScope.command`. On Windows, double-click `启动EventScope.bat`. On Linux or if the launcher is unavailable, open a terminal in the same folder and run the command for your system.

**macOS / Linux**

```sh
python3 -B -S -X utf8 run.py
```

**Windows PowerShell**

```powershell
py -3 -B -S -X utf8 run.py
```

Keep the terminal open. If your browser does not open automatically, copy the full local address from the terminal. **Keep this link private.** It contains a temporary session credential. Press `Ctrl+C` to stop the service.

## Follow four filings offline

On first launch, open the fictional cash acquisition of Alto Systems in the offline workspace. Advance through four Form 8-K filings in disclosure order. Each step reveals only the materials available by that date. You need no account or API key.

1. **Start a record.** Find **ALTO** on the workbench and select **查看公告** (View filing), then **发起研究** (Start research). The March 3 agreement proposes $26 in cash per eligible share. Shareholder approval and regulatory review are still pending. Select **加入跟踪** (Track event).
2. **Check what changed.** Select **下一披露日** (Next filing date) and **检查更新** (Check for updates). Open the April 10 filing with **查看原文**. Regulators have requested more information. The waiting period is longer and the price remains $26. Choose **核对关联** (Compare filings), then **确认关联并研究** (Link and research).
3. **Revisit earlier conclusions.** Repeat the process for May 15 and June 2. At the time of the vote, shareholders had approved the deal and regulatory review was still open. The June filing confirms closing. Open each report to see what information was available then.

![The June 2 filing awaits review above three confirmed reports on the timeline](docs/tracking.png)

*The closing filing appears as a candidate. It becomes the fourth entry only after you confirm the link.*

[First demo report](docs/report.png) · [Replay the example](docs/GUIDE_EN.md#follow-a-fictional-merger-offline)

## Monitor real companies

| Goal | Where to start | Model requests |
| --- | --- | --- |
| Read filings | In **设置**, choose **在线 SEC**, enter your own contact email, select **仅查阅公告** and save. | None |
| Follow companies | In **公司监控**, add tickers or CIKs. Check manually or every 15, 30 or 60 minutes. | None |
| Research a filing | Select **启用模型研究** and enter your key. Choose your materials and confirm. | May incur charges |
| Update a timeline | In **我的跟踪**, inspect a candidate and decide whether it belongs to your event. | Comparing and linking each require confirmation and may incur charges. |

The monitor covers the last 30 US Eastern calendar days. Keep the local service running for scheduled checks. Filings may be delayed or missing. Tags are rule-based leads. Check the last successful refresh and read the original filing.

## Costs and privacy

- **Your provider sets the price.** Use DeepSeek, OpenAI or a compatible public HTTPS Chat Completions endpoint. Saving settings sends no model request. Confirming a connection test may incur charges. One research operation can involve many requests. Defaults allow 20 requests per operation and 100 per local day, including failures and retries. Check your provider's billing records for actual costs.
- **Check the destination.** SEC requests include your contact email. Research requests may send filing text, exhibits, questions, relevant history and preferences to the provider you select. Submit only material you can share.
- **Protect local records.** The server listens on `127.0.0.1`. The app keeps the API key in memory for the current process. The `.eventscope` folder in your home directory contains settings, email, cache and research history. The app does not encrypt that folder. Keep it private and keep the service off the public internet.

## Terms of use

EventScope was developed by the project team. Individuals may download, install and use this project free of charge for personal study, research and other non-commercial purposes. **Commercial use, sale and redistribution require prior written permission from the project's copyright holders.** Bundled third-party components remain subject to [their own licenses](THIRD_PARTY_NOTICES.md).

EventScope helps you read public filings. Reports can miss or misinterpret information and do not constitute investment advice. The live workspace provides no real-time quotes. The app cannot execute trades.

[User guide and troubleshooting](docs/GUIDE_EN.md) · [Offline checks](docs/GUIDE_EN.md#run-the-offline-checks) · [Reporting issues safely](docs/GUIDE_EN.md#report-an-issue)
