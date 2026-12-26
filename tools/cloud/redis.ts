import { Redis } from "@upstash/redis";

/**
 * Serverless HTTP Redis client (Upstash REST).
 * Reads UPSTASH_REDIS_REST_URL + UPSTASH_REDIS_REST_TOKEN from the environment.
 *
 * Note: the Go gateway / Python writer still use GW_REDIS_URL (rediss:// TCP)
 * for streams and Lua. Use this client for JS/TS cache, sessions, and rate limits.
 */
export const redis = Redis.fromEnv();

export default redis;
