// Entry: read the status data and build the page
import { createApp } from 'vue'
import App from './App.vue'
import { feed, initFleet } from './fleet'
import { loadSets } from './lib/data'
import { connect } from './lib/send'
import { icons } from './lib/icons'
import { xfade } from './lib/xfade'
import './style.css'
import './base.css'

initFleet(await loadSets())
createApp(App).use(icons).directive('xfade', xfade).mount('#app')
document.getElementById('boot')?.remove()
// Wait for the DB after the page is shown (where it is not available, the answer can take a while)
connect(feed)
