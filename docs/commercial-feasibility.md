# Should Photowall go on sale?

19 December 2026 · Sweden · Review of [the offer and cost model](mvp-assessment.md) and [the implementation plan](mvp-implementation-plan.md)

**I would keep the app and pause the commercial launch. I would spend 0 SEK on the next hosting experiment for now.** Photowall already has value for events you help run. The proposed business needs a steady supply of strangers who will find it cheaply, trust it with a one-off occasion and use it with almost no help. I found no evidence of that sales channel, paid bookings or measured support time in the project materials. That leaves too little basis for betting money on volume.

The best case for going ahead is low cash overhead. With free referrals and unpaid labour, even a few bookings a month could cover a lean service. The strongest argument against it is how little work a sale can fund. **At the proposed prices, about 16 minutes of your time consumes the entire average margin**, before paying for marketing or fixed costs.

## What would the customer buy?

The proposed 99 SEK for 24 hours or 129 SEK for 72 hours buys a live display, guest photo collection and an offline keepsake. The proposed limits are 250 photos or 2 GiB, with a further day for organizer export. The 25 concurrent guests in the plan are a test target, not a headcount limit.

| What the organizer can choose | Implication for Photowall |
| --- | --- |
| [Eventograph](https://www.eventograph.com/) advertises a free QR album with a live wall, 5 GB, up to 2,000 files and 15 days from first upload. Anyone with the link can delete files on the free tier. | A free product already covers the main attraction. Keeping control with the organizer matters more than beating a paid rival by 50 SEK. |
| [Digipic](https://digipic.se/priser) offers moderation across plans and 500 uploads for 149 SEK with three months of storage. Its [slideshow guide](https://digipic.se/guider/live-bildspel-tv-projektor) puts live projection on Event (349 SEK) and Grand, with optional approval before display. | There is a credible opening for a cheaper controlled live wall. A guest photo can reach Photowall's screen before anyone removes it. That distinction matters at a public event. |
| [Pixora](https://www.pixora.se/) advertises 349 SEK for live slides, photos and video, with 90 days of access. | Raising the price brings tougher comparisons. A higher price needs a specific service the buyer values. |

These are advertised offers. I did not test the services or verify their sales. A host can also use an existing group chat if collecting photos is enough.

**The clock works against the buyer.** Under the plan, buying on Wednesday to prepare and test Saturday's projector can exhaust even the 72-hour package before the party. Buying on the day moves setup risk to the busiest hours. The organizer then has a short window to rescue the archive. I would test whether a host will commit to a particular date, with a rehearsal beforehand and an agreed handoff afterwards. The offline gallery is a good reason to care about that handoff.

## How much money is actually at risk?

There is no firm launch quote. The following is a decision model, in SEK, before income tax. It counts only future spending. Past work is sunk.

* **Up front.** A demo with synthetic photos on an existing computer can cost zero extra. [Stripe Sweden](https://stripe.com/se/pricing) lists no setup fee on standard pricing. The project shows no need for a large hardware purchase. Get actual quotes for any new business administration, insurance, professional review, setup help and paid promotion before committing. The scenarios below are spending amounts to test, not estimates of required fees.
* **Recurring.** The repo's illustrative gateway and demo cost about 51/month at its assumed 10 SEK/USD. [Loopia's announced .se renewal](https://support.loopia.se/wiki/nya-priser-fran-29-december-2026/) is 411.25/year including VAT from 29 December, if a separate domain is needed. Together that is about 85/month. I use **150/month** to leave 65 for other services. That allowance could easily be too small for backup, monitoring, email, bookkeeping and a separate storefront. Existing host permission and spare capacity are unconfirmed.
* **Per booking.** Assume equal sales of both tiers, consumer prices including 25% VAT, standard EEA cards at [1.5% + 1.80](https://stripe.com/se/pricing), and the repo's temporary hosting estimate including export time and 8 GB outbound. [Fly's price list](https://docs.fly.io/about/pricing) supports the European transfer and disk rates. Compute varies by region. These are unmeasured estimates.

| Per sale | Customer pays | After VAT | Card fee | Hosting | Left before sales and service |
| --- | ---: | ---: | ---: | ---: | ---: |
| 24 hours | 99 | 79.20 | 3.29 | 5.00 | 70.91 |
| 72 hours | 129 | 103.20 | 3.74 | 8.50 | 90.96 |
| Equal mix, rounded | 114 | 91.20 | 3.51 | 6.75 | **80.94** |

Figures use unrounded inputs for the mix. Check [Swedish VAT rates](https://www.skatteverket.se/foretag/moms/momssatser.4.58d555751259e4d66168000409.html) and [small-business eligibility](https://www.skatteverket.se/foretag/moms/momsregistrering/momsbefrielseforarsomsattningpahogst80000kronor.4.3152d9ac158968eb8fd1efe.html) for the actual seller. With no output VAT and identical costs the average rises to 103.74. Input costs may change too.

### Bookings needed to break even in year one

Divide upfront spend plus 1,800 annual overhead by the amount left per sale, rounding up. The last column also values time spent per booking. The assumed 20 SEK to win each customer and 300 SEK/hour for time are sensitivity tests. Neither has been measured.

| Upfront spend | Free referrals, unpaid time | 20 per sale, unpaid time | 20 per sale plus 10 minutes of work |
| ---: | ---: | ---: | ---: |
| Amount left per sale | 80.94 | 60.94 | 10.94 |
| 0 | 23 | 30 | 165 |
| 1,000 | 35 | 46 | 256 |
| 5,000 | **85** | **112** | **622** |
| 10,000 | 146 | 194 | 1,079 |

At **five sales a month**, free referrals leave just **3,056 SEK** for upfront costs after a year. Spending 20 per customer cuts that to 1,856. Counting ten minutes of work as well leaves a **1,144 SEK loss before any startup cost**. The service would keep losing money at that rate if you value those minutes. With 5,000 upfront, even the free-referral case takes about 20 months at five sales a month.

Several assumptions favour launching. There are no refunds, failed payments, emergency calls or ongoing maintenance in that table. Just 40 more hours of development at 300/hour adds 12,000 to recover, equivalent to another 149 sales even at 80.94 each. One hour spent finding four buyers costs 75 per sale in time alone. A one-off host offers no dependable repeat revenue to recover that cost. Even the 85-sale case needs 4,250 qualified visits a year at a hypothetical 2% conversion rate. The plan describes where to put the checkout and leaves open how to get those visitors.

## What the software has proved

The small Flask app is a sensible fit for one supervised event. [Local staging](mvp03-staging.md) handled two events with 25 concurrent clients each and verified the exported originals at 250 photos and 2 GiB apiece. The [beta](https://github.com/erikallemann/photowall/tree/86509120e94f9bf4f89c4e7fd574e711d67d8a28) adds Swedish UI, batch selection, projector views, smaller previews and organizer-only export. The [rehearsal notes](https://github.com/erikallemann/photowall/blob/a3919b34f91ea13b8f8982ed13bc4aa76df1b099/docs/matildasdag-beta.md) document preparation and synthetic tests. I found no post-event account of guest participation, organizer effort or willingness to pay. Ask the organizer what went wrong, who needed help and whether they actually saved and reopened the archive.

Three issues change the commercial decision.

1. **The promised deadlines do not work end to end.** I checked both [main](../photowall.py) at `e6829ee` and the beta at `8650912` with Flask's test client and temporary synthetic photos. After expiry the gallery and ZIP returned 410 while an authorized upload still saved a photo (201). During an active event a viewer alone could download the ZIP on main (200) and was denied on the beta (403). Neither revision delivered the separate export window or verified deletion. The deployment gateway could change these outcomes.
2. **An export can stall the wall.** Full local ZIP responses took 50–69 seconds with extended timeouts. Generation occupies the single synchronous worker. A restart with the same disk says little about losing the disk. Someone must handle failures during the party and ensure a usable export afterwards. Ten quiet minutes per booking may be optimistic.
3. **Selling unattended events is a second project.** Payment reconciliation, reliable activation, isolation, quota enforcement, backup recovery, retention terms, deletion and refunds all need an owner. The [live runbook](mvp03-live-runbook.md) still has pending results. The earlier model puts the two hosting options just USD 1.50 apart per month at 20 events. Three minutes of labour at the assumed rate costs as much as that difference.

## What would change my mind

I would allow **four hours, no new spending and two weeks** for one sales test. If even that sounds unappealing, keep Photowall for personal events and stop here.

1. Show an existing demo and the free alternative to ten unrelated organizers with dates and screens, ideally through a venue, DJ or university society. Ask which they would choose. Show the real limits. Ask for a written, date-specific expression of intent at 129 SEK. Take no money and make no delivery promises.
2. If they want help, test a separate **399 SEK assisted offer** with a QR card, remote projector rehearsal and offline gallery handoff. At 25% VAT, 8.50 hosting, 50 acquisition spend and half an hour of work, about **103 SEK** remains after the card fee. At an hour it loses about 47 SEK. Record all effort, including failed leads, and keep the two offers' results separate.
3. **Stop if fewer than three choose the same offer.** Three is a deliberately small threshold for further investigation. It cannot establish demand at scale. Before funding a rollout, require a repeat source of bookings, measured time per event and a credible route to paying back the actual budget within a year. Resolve access, recovery, deletion and customer terms before taking payment or real guest photos for a commercial pilot.

The most promising buyer is someone who already supplies the screen and can bring multiple events. If nobody in that position wants to offer Photowall, I would leave the commercial backlog parked. A useful personal project is a good outcome on its own.
