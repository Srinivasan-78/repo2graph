from h import *
case("debounce",{"z.js":"function debounce(){}\nmodule.exports={debounce}\n","a.js":"const debounce = require('lodash/debounce');\nfunction run(){ debounce() }\n"},types=("CALLS","CALLS_EXTERNAL"))
case("debounce, z unrelated no cjs",{"z.js":"export function debounce(){}\n","a.js":"const debounce = require('debounce');\nfunction run(){ debounce() }\n"},types=("CALLS","CALLS_EXTERNAL"))
case("esm default ext",{"z.js":"export function debounce(){}\n","a.js":"import debounce from 'lodash/debounce';\nexport function run(){ debounce() }\n"},types=("CALLS","CALLS_EXTERNAL"))
