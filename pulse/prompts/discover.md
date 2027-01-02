---
name: discover
version: 1
---
Task: find the themes that describe what these Groww reviews are about. Groww is an Indian app for stocks, mutual funds, SIPs, F&O, IPOs, gold and UPI payments. The reviews are a sample from several weeks, spread across star ratings.

Rules:
- Propose at most 5 themes. Fewer is fine if the reviews don't support 5.
- Themes must not overlap: each review should clearly belong to one theme. Don't make both "Payments" and "Adding funds"; merge them.
- A theme is a topic the product team can act on, such as "KYC and onboarding", "Withdrawals and payments", "App speed and crashes", "Customer support" or "Charges and brokerage". Sentiment is not a theme: "Happy users" and "Complaints" are not themes. Praise about a topic belongs to that topic.
- Each theme has an id (lowercase letters, digits and underscores, starting with a letter, such as "kyc_onboarding"), a short name (at most 6 words), a one-sentence description of which reviews belong to it, up to 5 example review ids from the sample, and up to 8 key terms.
- You are also given the current themes. Keep them, with the same ids, names and descriptions, unless the reviews clearly show one is missing, unused or should be split or merged. Stable themes keep week-to-week numbers comparable. If you keep a theme but must reword it, keep its id.
- Set "changed" to false if you kept the current themes exactly, and give a one-sentence "reason" for any change. Don't quote reviews in the reason.
