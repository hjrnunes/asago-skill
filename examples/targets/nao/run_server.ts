// nao's own index.ts hardcodes port 5005 and is not importable as a function, so this imports
// startServer instead of editing the clone. The compose file publishes the port on 127.0.0.1 only.
import { startServer } from './repo/apps/backend/src/app';

startServer({ port: Number(process.env.SERVER_PORT ?? 5005), host: '0.0.0.0' }).catch((err) => {
	console.error('Failed to start server:', err);
	process.exit(1);
});
