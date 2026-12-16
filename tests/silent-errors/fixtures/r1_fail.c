/* Every line marked with an expectation comment is a silent timeout. */
static int wait_silent(struct completion *c, wait_queue_head_t *wq, bool cond)
{
	unsigned long left;
	int rc = 0;

	pr_warn("demo: an unrelated report earlier in the block\n");
	left = wait_for_completion_timeout(c, msecs_to_jiffies(5000));
	if (left == 0) /* expect R1 */
		return -ETIMEDOUT;
	if (cond)
		return -ETIMEDOUT; /* expect R1 */
	while (!wait_event_timeout(*wq, /* expect R1 */
				   cond, HZ)) {
		cpu_relax();
	}
	if (cond) {
		if (rc) {
			pr_err("a report in a nested block does not count\n");
		}
		rc = -ETIMEDOUT; /* expect R1 */
		goto out;
	}
	left = wait_event_interruptible_timeout(*wq, cond, HZ);
	if (left <= 0) /* expect R1 */
		return -EINTR;
out:
	return rc;
}
