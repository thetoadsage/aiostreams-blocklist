# AIOStreams blocklist

A community blocklist updated automatically every six hours by a self-hosted server.

<p align="center">
  <a href="manifest.json">
    <img src="docs/images/block-count.svg" width="512" alt="Current unique blocks in the AIOStreams blocklist">
  </a>
</p>

[Add to AIOStreams](#add-to-aiostreams) · **[Visual guide to contributing blocks](#contribute-your-own-blocks)**

## Add to AIOStreams

1. Open the AIOStreams **Dashboard → Blocklists → Sources**, then click **Subscribe to a list**.

   ![Open Blocklists in the sidebar and click Subscribe to a list](docs/images/blocklists-sources.png)

2. Paste this address into **List URL(s)**:

   ```text
   https://raw.githubusercontent.com/thetoadsage/aiostreams-blocklist/main/blocklist-all.ndjson.gz
   ```

3. Set **Trust** to **full** and **Refresh (hours)** to **6**, then click **Subscribe**.

   ![Subscription dialog with the list URL, full trust and a six-hour refresh interval](docs/images/subscribe-to-blocklist.png)

## Contribute your own blocks

Publish your instance's own blocks to a GitHub Gist so they can be included here. You'll need access to your instance's Dashboard and some locally recorded blocks.

> [!TIP]
> **Visual guide** — Expand the screenshot panels below steps 2 and 5 to see exactly where to click.

### On GitHub — create your token

1. [Create a fine-grained GitHub token](https://github.com/settings/personal-access-tokens/new). Name it `AIOStreams blocklist`, choose **your own personal account** as **Resource owner**, and set an expiration.
2. Leave **Repository access → Public repositories** selected. Under **Permissions → Account**, click **Add permissions**, select **Gists**, and set its access to **Read and write**. Click **Generate token** and copy it. No repository write permissions are needed.

<details>
<summary><strong>📷 Show screenshots — Create a GitHub token</strong></summary>

Name the token, select **your own personal account** as Resource owner, and choose an expiration:

![GitHub fine-grained token form with the token name, personal resource owner and expiration](docs/images/github-token-owner.png)

Leave Repository access on **Public repositories**. Under Account permissions, click **Add permissions** and select **Gists**:

![GitHub token permissions with Add permissions and Gists highlighted](docs/images/github-token-add-gists.png)

Set Gists access to **Read and write**, then click **Generate token**. Copy the token into AIOStreams; keep it private.

![Gists Read and write permission and Generate token button highlighted](docs/images/github-token-gists-permission.png)

</details>

### In your AIOStreams dashboard — publish your list

3. In **Dashboard → Blocklists → Publishing**, click **Add target** and choose **GitHub Gist**.
4. Enter a name, set the push interval to **6 hours**, and paste your token into **GitHub token**. Leave **Gist ID** blank so AIOStreams creates it. Under **Files to push**, choose **native** format and **local (own verdicts)** scope. Local shares your own blocks without republishing subscribed lists. **Create as public gist** is optional; secret Gists also work and are readable by anyone with their URL.
5. Click **Add target**, then the target's **Push now** upload button. Wait for **Pushed 1/1 file**, then click the copy icon beside `blocklist-local.ndjson` in that target's row. Keep the target **Enabled** for automatic updates.

<details>
<summary><strong>📷 Show screenshots — Publish your list in AIOStreams</strong></summary>

Open Publishing and click **Add target**. The existing target shown in these screenshots uses **2h**; use **6 hours** when creating your new target as described above.

![Blocklist Publishing page with Add target and the Publishing sidebar icon highlighted](docs/images/blocklist-publishing.png)

Set up a GitHub Gist target with a **6-hour** interval, **native** format and **local (own verdicts)** scope. The token field is blank in this example; paste your generated token there. Leave **Gist ID** blank.

<img src="docs/images/add-publish-target.png" width="500" alt="Add publish target form with GitHub Gist, a six-hour interval, a blank token and Gist ID, native format and local scope">

Click **Push now** (1). When Status shows **Pushed 1/1 file**, copy the list URL using the icon beside `blocklist-local.ndjson` (2), in your Gist target's row.

![Successful GitHub Gist target with Push now and the copy list URL icon highlighted](docs/images/push-and-copy-gist.png)

</details>

### Back on GitHub — share your list URL

6. [Open an issue](https://github.com/thetoadsage/aiostreams-blocklist/issues/new) with the copied list URL, or submit a pull request adding it to [sources.json](sources.json). Share the URL only, never your token.

### Or share your Gist on Discord

You can also post your Gist link in the **blocklist thread** on the **AIOStreams Discord**. It will be added to the sources. Share only your Gist link, never your token.

Keep your token private and replace it in AIOStreams before it expires. [GitHub token guide](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens#creating-a-fine-grained-personal-access-token).

## Updates

- Checks [community sources](sources.json) every six hours using a server timer. Source changes are picked up on the next run.
- Keeps every published block, including blocks from sources that later shrink or are removed.
- Keeps the last working list if an update fails.

[Recent updates](https://github.com/thetoadsage/aiostreams-blocklist/commits/main/) · [Current entry count](manifest.json)

## Growth over time

Unique blocks shows the two weeks ending at the latest feed publication. Active sources goes back to the first commit. Each dot marks a count change. Dates are UTC.

![Unique blocks per commit over the last two weeks](docs/images/block-growth.svg)

![Configured community sources per commit since the original export](docs/images/source-growth.svg)

## Backup

[Download the current list](blocklist-all.ndjson.gz) or the [original export](baseline/original.ndjson.gz) to import manually in AIOStreams.
