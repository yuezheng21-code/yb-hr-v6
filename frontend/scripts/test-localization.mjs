import { fileURLToPath } from 'node:url';
process.chdir(fileURLToPath(new URL('..', import.meta.url)));
import { build } from 'vite';
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
try {
 await build({configFile:false,logLevel:'error',esbuild:{jsx:'automatic'},build:{ssr:'tests/localization.test.jsx',outDir:'.localization-tests',emptyOutDir:true,rollupOptions:{output:{format:'cjs',entryFileNames:'suite.cjs'}}}});
 execFileSync(process.execPath,['--test','.localization-tests/suite.cjs'],{stdio:'inherit'});
} finally { fs.rmSync('.localization-tests',{recursive:true,force:true}); }
