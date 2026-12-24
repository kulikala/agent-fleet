// Stand-in for the notifier (AGENT_FLEET_SENDER runs it in place of sending to a Claude session; the arguments are
// the recipient and the text). The periodic step tells the session about changes; here each notice becomes one line
// of the file named by AGENT_FLEET_MOCK_NOTICES, which the mock's session reads to wake up.
import { appendFileSync } from 'node:fs'

appendFileSync(process.env.AGENT_FLEET_MOCK_NOTICES as string, JSON.stringify({ to: process.argv[2], text: process.argv[3] }) + '\n')
