
# Karnataka borewell and groundwater check (with daily live data)

A GitHub Pages site made of:

| File | What it is |
|---|---|
| `index.html` | The page. Works offline. When online it loads `data/latest.json`. |
| `data/latest.json` | Station readings summarised by taluk. Rewritten daily by the job. Starts empty. |
| `data/taluks.json` | Taluk boundaries the job uses to put each station in a taluk. |
| `pipeline/update_groundwater.py` | The job. Downloads the telemetry files and writes `latest.json`. |
| `.github/workflows/update-groundwater.yml` | Runs the job every day at 03:30 UTC. |

## Setup (about 10 minutes)

1. Create a **public** repository on GitHub and upload everything in this folder, keeping the folder structure. Make sure the `.github` folder comes with it.
2. **Settings → Pages**: under "Build and deployment" choose **Deploy from a branch**, branch `main`, folder `/ (root)`. Save. After a minute the page is at `https://<your-name>.github.io/<repo-name>/`.
3. **Settings → Actions → General → Workflow permissions**: choose **Read and write permissions**. Save.
4. **Actions tab → Update groundwater data → Run workflow.** Open the run and read the log.
5. Open your page. In **Data pack → Live data**, leave the address blank and press **Check for updates**.

## Read the first log carefully

This job was written without being able to download the real files, so the column detection is a best guess. Look for these lines in the log:

```
COLUMNS header: [...]      the real column names in the file
COLUMNS chosen: {...}      what the script decided each one means
COLUMNS check: latest reading date = 2026-..-..
```

If the log says it could not find a column, or `chosen` shows something wrong (for example the well depth picked as the water level), tell the script which column is which. In **Settings → Secrets and variables → Actions → Variables**, add a variable called `COLUMN_MAP`, for example:

```
{"time":"Date_Time","station":"Station_Code","level":"GWL_mbgl","lat":"Latitude","lon":"Longitude"}
```

Run the workflow again. The keys you can set are `time`, `station`, `name`, `lat`, `lon`, `district`, `taluk` and `level`.

You can also test on your own computer with a CSV you downloaded:

```
pip install -r pipeline/requirements.txt
python pipeline/update_groundwater.py --local karnataka_tel_gw_wl_six_hourly_data_2026_2.csv --out /tmp/test.json
```

## Things that can go wrong

- **The job fails.** The old `latest.json` stays in place, so the page keeps showing the last good data. The page says how old the data is.
- **The portal changes file names or columns.** Update `COLUMN_MAP`, or the `FALLBACK_URLS` list in the script.
- **Stations with no coordinates.** The script falls back to the taluk name in the file. Stations it cannot place are counted in the log as "not placed in a taluk".
- **Quality.** Stations with no reading in 7 days, or the same value for 14 days, are flagged and left out of taluk medians when others are available. Readings outside 0 to 300 m are dropped as sensor errors.
- **Scheduled jobs on GitHub can pause** if a repository has no activity for a long time. The daily commit normally prevents this. Check the Actions tab now and then.
- **Licence.** The National Water Data Portal lists this dataset's licence as "No License Provided". Ask NWIC (helpdesk-nwic@gov.in) about reuse before sharing the page widely.
- **Company accounts.** If you use a company GitHub account, check your IT policy on public repositories.

## What the numbers mean

Levels are metres below ground. A bigger number means deeper water, which is worse. "Last year: 1.5 m deeper" means the water table fell by 1.5 m. A station reading describes one monitoring well, not your borewell.

