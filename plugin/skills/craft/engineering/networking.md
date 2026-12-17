# engineering: networking

Multiplayer, servers and online features: who has authority, how state travels, and how
the game hides latency.

## Design questions

- **Need**: real-time multiplayer, turn-based, asynchronous (ghosts, leaderboards), or
  none. Real-time multiplayer multiplies the cost of every feature: say so to the user.
- **Topology and authority**: a server that decides (cheat-resistant, costs hosting),
  one player hosting, or lockstep peers.
- **Latency budget**: what play tolerates, and what is predicted on the client.
- **Hosting**: who runs and pays for the server (the `web-server` distribution target).

## Choosing a solution

- The transport follows the game: reliable streams for turn-based and most small action
  games, unreliable datagrams for fast real-time play.
- The engine's multiplayer layer when it has one; a server framework for rooms and state
  sync when the game needs a server.
- Hosting cost, and who pays it, is part of the choice: tell the user.

## Rules for the implementer

- The server (or host) validates every client message; never trust the client.
- The simulation is the same code on both sides, run at a fixed tick.
- Messages are versioned and small: send inputs or changes, not whole states, once the
  prototype works.
- Every network feature runs in local tests with simulated latency and packet loss.

## How to verify

- A headless test runs a server and two clients in one process or on localhost, with
  simulated latency, and checks they agree on the state.
- Cheating attempts (a client sending an impossible move) are rejected in a test.
- How play feels with real latency is the human's call, on two machines.
