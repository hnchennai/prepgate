# Try PrepGate in 10 minutes

This walk takes a made-up loan book from upload to evidence pack, on one laptop. It is written for a Chief Data Officer who has not seen PrepGate before.

What you press and what you see are in **bold**. Each step ends with one line to say if you are showing it to someone.

- The data is synthetic. No real person or loan is in it.
- PrepGate is a pre-flight check, not a certification.
- PrepGate maps its results to the RBI data governance guidance of July 2026. That guidance is a draft, so the mapping can change.

## Before you start

Open a terminal in the PrepGate folder and type:

```
./prepgate
```

The first start installs what PrepGate needs, builds it and makes the sample files. That needs the internet once. After that you can turn the network off. Every later start takes a few seconds.

Wait for **PrepGate is running.** The line gives the address to open. It is http://127.0.0.1:3000 unless you chose another port.

## The walk: a retail loan book

### 1. Open PrepGate

Open the address in your browser.

You see **Runs**, **No runs yet** and **Engine running**.

Say: "This page and the engine behind it both run on this laptop. Nothing is sent anywhere."

### 2. Choose a sample

Press **New run**. Under **Use a sample file**, choose **Retail loan book (CSV)**.

The whole form fills in. The box **This file is synthetic test data** is ticked. The outcome column is named too, because a credit model needs one.

Press **Upload and inspect**.

Say: "This is the kind of file a lender would hand to a model team. It has 1,00,000 rows."

### 3. See what Inspect found

Inspect takes about 10 seconds on a recent laptop. The page follows it by itself.

You see **Inspect is done**, with **Columns profiled 42**, **Columns tagged PII 9** and **Checks with findings 31**.

Say: "Nobody told it which columns hold personal data. It found 9."

### 4. Look at the columns

Press **Open the profile**.

You see each column with its type, its missing rows and the shape of its values. A PAN shows as **AAAAA9999A**. The top of the page says **No cell value is shown.**

Go back to the run and press **Open the checks**. You see **42 checks, 260 results** and **Found something (92)**. Open **15-digit truncation** to read why it matters: in **13,184 of 20,246 cells** of `bank_account_no`, Excel seems to have turned the last digits to zeros.

Say: "You can judge this file without seeing a single customer."

### 5. Apply with nothing changed

Go back to the run and press **Open the review**. Change nothing yet. Press **Go to Apply** at the top of the page, then press **Apply**.

The summary says **Columns masked 11** and **Kept with a reason 0**. Press **Start Apply**.

Apply takes about 12 seconds on a recent laptop. Then the run page shows **Credit model: Not ready**. Press **Open readiness** to see why. Each use has its own gates. A gate is a condition the file must meet for that use, whatever the score.

Two gates are not met. The first is **A unique loan key with 0.5% or fewer duplicates**. The second, **Core fields mapped and 95% filled**, gives the reason in one number: **10,550 cells emptied in the export.**

Almost all the loan numbers have 12 digits, as an Aadhaar number does. About one in ten also passes the Aadhaar check by chance, so PrepGate hid those to be safe. A few of the hidden ones look like mobile numbers instead. A model cannot join tables on a loan number that is hidden.

Say: "The safe default broke the loan key. That is a decision for a person, so it asks for one."

### 6. Make the decision

Press **New run**, choose **Retail loan book (CSV)** again and press **Upload and inspect**. When Inspect is done, press **Open the review**.

The first column is `loan_account_no`. It says **Apply keeps this column, except 10,550 cells the residual scan redacts.** The residual scan is the last look for personal data, just before the masked file is written.

1. Open the list **Masking** and choose **Keep** itself. It reads **Default (Keep)** now, and that is not enough: the default still lets the residual scan hide cells.
2. In **Keep reason**, type: Our own loan number, needed to join tables
3. Press Tab. The top of the page says **All changes saved.** The column now says **Apply keeps this column as it is.**
4. Press **Confirm high-confidence roles (37)**. PrepGate worked out what these columns are, and you agree.
5. Press **Go to Apply** at the top of the page, then press **Apply**.

The summary now says **Kept with a reason 1** and **Roles confirmed 38 of 42 columns**. Press **Start Apply**.

Say: "The person decides, and the reason goes on the record."

### 7. Read the verdicts

The run page now shows three verdicts:

- **Credit model: Ready with fixes**
- **RAG and LLM context: Not ready**
- **Collections bot: Not ready**

Press **Open readiness**. Each verdict lists its gates, what was measured and what is needed.

- The credit model has **2 warnings**. One is about columns that may leak the outcome, such as `closure_date`.
- The LLM use is not ready because `collector_remarks` is free text. PrepGate replaced the ID numbers in it, **but it may still hold names.** It hid 20 of the remarks whole, because it could not hide just the number in them.
- The collections bot is not ready because a few loans show a negative number of days past due. The card says **First: DPD not negative.** DPD means days past due.

Each card ends with **Cannot tell from this file**. PrepGate says what it does not know.

Say: "The same file can be fit for one use and not for another."

### 8. See that the uploaded file is gone

Go back to the run. Under **Raw file** you see **The uploaded file was deleted, and the engine checked it is gone.**

The page keeps the file's fingerprint, under **SHA-256 (file fingerprint)**. Anyone with the original file can work out the same number and show that this is the file that was checked.

Say: "The uploaded file is not kept. Its fingerprint is."

### 9. Download the results

Press **Evidence pack (PDF)**. The cover says **Pre-flight check. Not a certification.** It gives the run id, the fingerprint of the file and the version of every rule file that was used. The run id begins with the same characters that the run page shows after **Run**.

Press **Masked file (CSV)** and open it. The columns for name, PAN, Aadhaar, mobile, email and bank account now hold tokens. The same value gets the same token on every row, so rows can still be matched.

Say: "The model team gets the masked file. Risk and audit get the pack."

### 10. Check the detection

The sample was made with known personal data in it, so PrepGate can be marked against the answers. Open a second terminal in the PrepGate folder and type:

```
./prepgate proof
```

You see how much was planted, found and missed. The line to look for is **Nothing PrepGate looks for was missed.**

Two things to point out:

- PrepGate marks each number it takes for an Aadhaar number, and hides it. In free text, **28%** of these marks were right. All **40** real ones were found, and **100** other numbers were hidden with them. For Aadhaar in text it hides too much, not too little.
- The table ends with what PrepGate does not look for yet. **Names of people inside free text: 1,500** is the largest. These stay in the masked file unless you redact or drop the column.

Say: "It shows what it got wrong, as well as what it found."

### 11. Delete the run

Go back to the run and press **Delete this run**. Read the box, then press **Delete this run** in it.

The list of runs says that the run was deleted. The results, the masked file and the pack are gone from this laptop. Copies you downloaded stay where you saved them. The first run is still listed. Delete it the same way.

## A shorter walk: what Excel does to a file

This one takes about 3 minutes. It uses a bank's report saved as an Excel file.

### 12. Upload the Excel sample

Press **New run**, choose **Bank MIS extract (Excel)** and press **Upload and inspect**. Wait until the page says **Inspect is done**.

You see **Columns profiled 43** and **Columns tagged PII 9**. The column names are short codes such as `UID_NO`, and PrepGate still worked out which ones hold personal data.

### 13. Find the damage

Press **Open the checks** and look at these two:

- **IDs in scientific notation**, on `UID_NO`: **1,800 of 19,441 cells**. These Aadhaar numbers were stored as plain numbers, and Excel shows them like 4.12346E+11.
- **Mobile format**, on `MOB_NO`: **60 of 20,000 cells**. These are not valid mobile numbers any more.

Say: "This damage came from the spreadsheet, so it can be fixed at the source."

### 14. Apply and read the verdict

Go back to the run and press **Open the review**. Press **Go to Apply**, then press **Apply**, then **Start Apply**.

Wait for Apply to end. The page follows it by itself. Then you see **Credit model: Not ready**. Press **Open readiness**. PrepGate could not work out which column is the loan id, and it says so: **No column holds the role Loan id.**

A person can choose that role in the review, but only before Apply. To try it, start a new run with the same sample.

Delete the run when you are done. To stop PrepGate, press Ctrl-C in the first terminal.

## What to do if

**A port is taken.** PrepGate says which one, and leaves the other program alone. Stop that program, or start on another port:

```
./prepgate --port 3001
```

If it names the engine's port, use `--engine-port 8788`. PrepGate looks for a free port and gives you the whole command to type.

**The page does not open at all.** PrepGate has stopped. Type `./prepgate` in its folder again, wait for **PrepGate is running.** and reload the page. Your runs are still there.

**The page says the engine is not running.** Go to the terminal where you started PrepGate and read what it says. If it still runs, press Ctrl-C. Then type `./prepgate` again. Your runs are still there.

**PrepGate says that an earlier start was ended by force.** Its message gives one command that stops what was left. Type that command, then start PrepGate again.

**The run expired.** PrepGate deletes an uploaded file that waits 120 minutes without Apply. The run then says so. Start a new run with the same file.

**The first start stops at a step.** It names the step and gives one command that shows why. Check that you are online, then type `./prepgate` again.

**The samples are not offered.** Stop PrepGate and start it again. It makes any that are missing.
