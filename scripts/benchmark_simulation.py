"""Run repeatable population experiments without a browser or real-time waits."""

import argparse
import json
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


def run(seed, seconds, sample_interval=60, warmup=300, progress=False):
    random.seed(seed)
    server.initialize_simulation()
    samples = []
    min_herb = server.INITIAL_CREATURES
    min_fertile_herb = server.INITIAL_CREATURES
    peak_population = len(server.creatures)
    extinct_at = None
    herb_extinct_at = None
    herb_breeding_lost_at = None
    sample_ticks = max(1, round(sample_interval / server.TICK_SECONDS))
    species = (server.SPECIES_HERB, server.SPECIES_CARN, server.SPECIES_CROC)
    minimum_after_warmup = {s: float('inf') for s in species}
    absent_ticks = Counter()
    measured_ticks = 0
    for tick in range(round(seconds / server.TICK_SECONDS) + 1):
        if tick:
            server.step_simulation()
        counts = Counter(c.species for c in server.creatures)
        if server.sim_elapsed() >= warmup:
            measured_ticks += 1
            for s in species:
                minimum_after_warmup[s] = min(minimum_after_warmup[s], counts[s])
                absent_ticks[s] += counts[s] == 0
        min_herb = min(min_herb, counts[server.SPECIES_HERB])
        fertile_herb = sum(c.species == server.SPECIES_HERB and not c.is_old for c in server.creatures)
        min_fertile_herb = min(min_fertile_herb, fertile_herb)
        if fertile_herb < 2 and herb_breeding_lost_at is None:
            herb_breeding_lost_at = server.sim_elapsed()
        peak_population = max(peak_population, len(server.creatures))
        if not counts[server.SPECIES_HERB] and herb_extinct_at is None:
            herb_extinct_at = server.sim_elapsed()
        if tick % sample_ticks == 0 or not server.creatures:
            population = len(server.creatures)
            samples.append({
                't': server.sim_elapsed(),
                'population': dict(counts),
                'food': len(server.foods),
                'mean_energy': round(sum(c.energy for c in server.creatures) / max(1, population), 2),
                'mean_speed': round(sum(c.speed for c in server.creatures) / max(1, population), 2),
                'lineage_births': dict(server._lineage_births),
            })
            if progress:
                print(json.dumps({'seed': seed, **samples[-1]}), file=sys.stderr, flush=True)
        if not server.creatures:
            extinct_at = server.sim_elapsed()
            break
    return {
        'seed': seed, 'seconds': seconds, 'extinct_at': extinct_at,
        'herb_extinct_at': herb_extinct_at, 'min_herb': min_herb,
        'herb_breeding_lost_at': herb_breeding_lost_at,
        'min_fertile_herb': min_fertile_herb,
        'peak_population': peak_population, 'deaths': dict(server._deaths),
        'births': dict(server._births), 'lineage_births': dict(server._lineage_births),
        'warmup': warmup,
        'minimum_after_warmup': {s: n if measured_ticks else None for s, n in minimum_after_warmup.items()},
        'presence_after_warmup': {s: round(1 - absent_ticks[s] / measured_ticks, 6) if measured_ticks else None for s in species},
        'samples': samples,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seeds', type=int, nargs='+', default=[0, 1, 2, 3, 4])
    parser.add_argument('--seconds', type=float, default=600)
    parser.add_argument('--sample-interval', type=float, default=60)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--warmup', type=float, default=300)
    parser.add_argument('--progress', action='store_true')
    args = parser.parse_args()
    if args.seconds <= 0 or args.sample_interval <= 0 or args.workers < 1:
        parser.error('seconds, sample-interval and workers must be positive')
    if args.workers == 1:
        for seed in args.seeds:
            print(json.dumps(run(seed, args.seconds, args.sample_interval, args.warmup, args.progress)), flush=True)
    else:
        with ProcessPoolExecutor(max_workers=args.workers) as executor:
            futures = [executor.submit(run, seed, args.seconds, args.sample_interval, args.warmup, args.progress) for seed in args.seeds]
            for future in as_completed(futures):
                print(json.dumps(future.result()), flush=True)
