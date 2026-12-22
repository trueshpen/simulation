# Evolution simulation

A shared Flask/Socket.IO world with herbivores, carnivores, crocodiles, food,
inherited traits, and a river. The browser UI is in Czech. `info.txt` is the
original 2025 design; the current rules are described here and configured in
`server.py`.

## Run

```sh
python -m pip install -r requirements.txt
python server.py
```

Open http://localhost:5000. The first connection starts the world. Further
connections join the same world; Restart resets it for every connected browser.
Use a single server process: the world is stored in memory. The server explicitly
uses native threads, so eventlet is not required.

## Verification

```sh
python -m unittest discover -s tests -v
node --test tests/test_client.cjs
python scripts/benchmark_simulation.py --seeds 0 1 2 --seconds 3600 --sample-interval 600 --workers 3 --progress
python scripts/benchmark_simulation.py --seeds 3 4 5 6 7 8 9 --seconds 1800 --sample-interval 600 --workers 3 --progress
```

The headless benchmark runs fixed simulation ticks without real-time sleeps.
It reports each species' minimum population and proportion of time present after
an explicit 300-second establishment period. `lineage_births` counts offspring
of parents of the same species, separately from predator mutations in herbivore
litters. Samples retain these counters to distinguish established breeding
populations from occasional new mutants. It also records energy, speed, food,
causes of death, total extinction, and loss of herbivore breeding capacity.

`--workers` defaults to 1; `--progress` writes intermediate samples to stderr.
Python tests use the standard library; client tests use Node's built-in runner.
The original herbivore-only validation is historical evidence in
[docs/balance-results.json](docs/balance-results.json), not evidence for the new
coexistence model.

Validation on 2026-11-13 (Python 3.13): all three one-hour runs and all seven
half-hour holdout runs retained every species continuously after the five-minute
establishment period. Across those measured ticks, the populations never fell
below 127 herbivores, 25 carnivores or 21 crocodiles. Both predator lineages
continued reproducing beyond the first ten minutes in every run.

| Seed | Simulated duration | Final herbivores | Final carnivores | Final crocodiles |
| --- | ---: | ---: | ---: | ---: |
| 0 | 60 minutes | 186 | 38 | 43 |
| 1 | 60 minutes | 158 | 26 | 38 |
| 2 | 60 minutes | 208 | 40 | 42 |

Full observations: [hour-long runs](docs/coexistence-results.jsonl) and
[holdout runs](docs/coexistence-holdout-results.jsonl). There are 36 backend tests
and 7 client tests. The extinction dialog, drying landscape and successful
restart were also checked in a real browser. These results are finite seeded
experiments, not a guarantee of perpetual coexistence.

To inspect the extinction UI locally:

```sh
python tests/serve_ui_preview.py --extinction
```

Open http://127.0.0.1:5058. This test-only fixture exhausts the first population
after two seconds. Restart starts a normal world. It is not used by `server.py`.

## Coexistence model

The earlier model kept pushing inherited speed and sight upward by an average
5% per generation while food intake had a fixed ceiling. Predator lifetimes also
ended soon after their first litters, and blind predators could not actively find
food or mates. Helping only herbivores did not establish persistent predator
populations.

The current model changes those mechanisms together:

- Trait mutations are symmetric, from 0.9 to 1.1 times the parents' average.
  Natural selection can still change traits, but there is no mandatory upward
  drift in metabolic demands.
- Two independent plant-growth attempts occur per tick, each with probability
  0.7, with a shared cap of 550 plants. All plants grow on land.
- Herbivore litters mutate into carnivores with probability 2.5% and crocodiles
  with probability 1.5%. These are ordinary offspring funded by their parents.
  Long-lived predators need less mutation pressure than the old 8%/4% rates.
- Predators use nearby scent/vibration cues even without inherited sight:
  carnivores detect prey within 160 pixels and crocodiles within 120. Mate cues
  reach 220/250 pixels respectively. Crocodile hunting remains restricted to
  water and its immediate banks. Vision still has its inherited cone and cost.
- Sated predators rest. Idle crocodiles wait in water, conserving energy between
  prey encounters. Reproduction and mate-seeking require at least six living
  herbivores per existing predator of that species, in addition to energy,
  maturity, distance and cooldown. Scarce prey therefore suppresses predator
  births and unnecessary mate-seeking without protecting any animal from death.

| Species | Metabolic multiplier | Maximum adult phase | Old-age duration |
| --- | ---: | ---: | ---: |
| Herbivore | 0.60 | 80 seconds, or three litters | 30 seconds |
| Carnivore | 0.25 | 120 seconds | 30 seconds |
| Crocodile | 0.10 | 240 seconds | 60 seconds |

Maturation takes 5 seconds, or 10 for crocodiles. Age is measured independently
of reproduction, so an isolated animal is not immortal. Old herbivores are
infertile; old predators remain fertile until death. The fasting timeout is
20 seconds divided by the species' metabolic multiplier, and applies only below
50 stored energy. Zero energy is fatal after that tick's feeding opportunity.

Energy accounting remains bounded:

- Movement/speed/vision costs are 0.02/0.01/0.003 per tick, scaled by the species'
  metabolism. Movement is charged for the actual step, stopping at the target.
- Each parent pays 20 per herbivore offspring or 35 per predator offspring and
  keeps at least 30 in reserve. Offspring receive exactly that transfer, even
  when species mutates; affordable litter size depends on both parents.
- Predators receive at most 70 energy per kill and no more than the prey contains.
  Feeding has a six-second cooldown and stops at 70 energy. Plants give 30 energy
  with a three-second cooldown. Stored energy is capped at 150.
- New sight mutations start at 25-40 pixels, beyond the 20-pixel feeding radius,
  and inherited sight is capped at 100. Hungry small herds forage instead of
  gathering around infertile or hungry partners.

The only external energy input is plant growth after the initial population.
There is no automatic animal reseeding, protected population floor, automatic
restart, or immunity for the last survivors. Extinction remains possible in a
stochastic closed ecosystem; benchmark results describe particular seeds and
simulation durations rather than an indefinite guarantee.

## Extinction and restart

The server marks the world extinct on the tick when its last creature dies,
writes one final history row, and stops time, food growth, simulation updates
and subsequent log rows. Reconnecting or sending a start request cannot revive
that world; an explicit restart creates a new one.

The browser displays a native modal dialog with the elapsed lifetime and a restart
button. Independently of the frozen model, the canvas turns to sand over 24
seconds: plants fade, the river dries, and six rotating tumbleweeds drift across
the landscape. Reduced-motion preferences render a static desert. Restart cancels
the animation, closes the dialog, resets the lists and history, and restores the
river. The button waits for the server response and reports connection failures.

![Extinction dialog and desert](docs/extinction-preview.jpg)

## Runtime behavior

Movement, aging, feeding, reproduction, statistics and display time use fixed
0.1-second simulation ticks. Pauses or slow rendering cannot age animals without
moving them. A slow server slows the whole model rather than starving animals on
wall-clock time.

One lock serializes ticks, restarts, snapshots and broadcasts. Connecting never
resets the world or consumes other clients' history. The client uses a world ID
to reset after shared restarts and deduplicates reconnect history. Both sides
retain the latest 150 history rows.

Food and creature searches use spatial indexes. Creature cells are updated after
movement and predation; equivalence tests compare indexed and full-list searches
using the same random seed. Reproduction counts are shared within a tick rather
than repeatedly scanning the whole population for each possible pair.

Changes in this checkout do not automatically update a separately hosted site.
Deploy the Python, template and static files together, restart the server process,
and reload the browser to use the new model and extinction UI.

## Deployment

There is no automatic deployment from this repo. `wsgi.py` is the entry point for
running the simulation as a service behind a reverse proxy.

Deploy `server.py`, `wsgi.py`, `requirements.txt`, `templates/` and `static/`
together, retaining the existing virtual environment, then restart the service.
The launcher must not monkey-patch with eventlet or initialize a second loop:
the first Socket.IO connection owns world initialization. A service restart
discards the in-memory world; browser reconnects join the newly started world.

Before replacing runtime files, back up the current files and launcher. Verify
the candidate with the production Python environment, then check the service,
public HTTPS assets, and Socket.IO connection after restarting. Reload existing
browser tabs so they use the matching client and server versions.

## Rendering and transport performance

The model still advances ten 0.1-second ticks per second. Regular network
snapshots are sent every second tick (5 Hz); extinction, connect and restart
responses are immediate. Coordinates are rounded to 0.01 pixels only in outgoing
snapshots. Internal energy, traits, movement and random decisions retain their
full precision. Every server process also has a unique world-ID prefix, so a
service restart cannot accidentally reuse a browser's previous history ID.

The client uses animation frames to interpolate positions and shortest-angle
turns between received states, without extrapolating past the latest state.
The river/background is cached, grass is drawn in one batch, statistics and
creature tables refresh at most twice per second, and table rows are retained
by creature ID. Hidden tabs stop drawing; reduced-motion preferences disable
interpolation. Extinction and restart still update the dialog and lists at once.

A comparison of the same seeded population cut estimated JSON traffic by about
67%, from roughly 0.95 MB/s to 0.31 MB/s. The complete internal world and random
state were identical after 300 simulated seconds. See
[transport measurements](docs/transport-performance.json).

The browser replay with 330 creatures reduced removed table rows from 17,160
to 14 over 30 seconds. The browser window was minimized during the animation
measurements, so their FPS values are throttled and are **not** evidence of
foreground frame rate. Raw results are in
[browser measurements](docs/browser-performance.json).

To capture a live world without restarting it (requires the optional
`python-socketio[client]` dependencies):

```sh
python scripts/observe_live.py --seconds 905 --output docs/live-observation.jsonl --snapshot live-snapshot.json
```

The observer records every received population in its minima, retains server
history rows, and reports stale data, disconnections and changes of world.
Use `continuous_observation` and the simulation-time span when judging a run;
wall-clock duration alone can include a sleeping or disconnected computer.
It can run directly on the server with `--url http://127.0.0.1:<port>` to avoid that
dependency. The interrupted local recording from November 13 is not a completed
15-minute observation.

On November 14 the observer ran on the production host for 905 seconds with no
restart or disconnect: 9,043 snapshots covered 904.2 simulated seconds, from
263.2 s to 1167.4 s. All three species remained present. Observed minima were
149 herbivores, 32 carnivores and 29 crocodiles; final populations were
186 / 37 / 41. The maximum gap between updates was 159.41 ms. Raw records:
[production observation](docs/live-observation-20261114.jsonl).
The optimization was deployed only after this observation completed; it changes
rendering/serialization, not ecology. Current validation: 40 Python tests and
10 client tests pass, including immediate extinction broadcasts and world-ID
uniqueness across server processes.

After deployment, a separate 60-second observation confirmed 5.02 updates/s,
no disconnections, and 59.9 seconds of simulation progress. All species were
present at its end (151 / 46 / 32); mean JSON traffic was 269.48 KiB/s for that
particular changing population. This short run verifies transport behavior,
not a second long-term ecology test. See
[post-deployment observation](docs/post-optimization-observation-20261114.jsonl).
The service was active without restarts or error-level journal entries, and
public asset hashes matched the local files.

To compare browser work using a captured snapshot and an archived client:

```sh
python tests/serve_performance_preview.py --snapshot live-snapshot.json --baseline path/to/previous-simulation.js
```

Open `http://127.0.0.1:5059/?mode=baseline`, then `?mode=optimized`. Each local
fixture displays its measurements after 30 seconds. Keep the window visible for
a meaningful frame-rate comparison. The fixture never changes the live world.
