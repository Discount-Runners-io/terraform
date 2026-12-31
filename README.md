# Terraform and OpenTofu on DiscountRunners

A reusable GitHub Actions workflow that plans on every pull request and applies on merge, on
[DiscountRunners](https://discountrunners.io) runners. Plans run on a normal runner; applies run
only on an on-demand runner, which is never taken back while the job runs.

Full guide: <https://discountrunners.io/docs/terraform>

## Use it

```yaml
# .github/workflows/terraform.yml
name: Terraform
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read
  id-token: write
  pull-requests: write

jobs:
  terraform:
    uses: Discount-Runners-io/terraform/.github/workflows/terraform.yml@v1
    with:
      working-directory: infra
      version: 1.14.3
      gcp-workload-identity-provider: projects/123/locations/global/workloadIdentityPools/github/providers/github
      gcp-service-account: terraform@my-project.iam.gserviceaccount.com
```

- `engine: tofu` runs OpenTofu instead of Terraform.
- `mode: drift` on a schedule reports changes made outside Terraform.
- `environment: production` makes the apply wait for that environment's reviewers.
- AWS (`aws-role-arn`) and Azure (`azure-client-id`, `azure-tenant-id`, `azure-subscription-id`)
  sign in through GitHub OIDC too. Anything else goes in the `env` secret as `KEY=VALUE` lines.

Every input is described at the top of
[`.github/workflows/terraform.yml`](.github/workflows/terraform.yml).

## Insights

After each plan and apply, the [`insights`](insights/action.yml) step sends each resource's
address, type, provider and identity attributes to your DiscountRunners account, so you can see
your estate across repositories. Values, sensitive attributes and secrets never leave the runner.
Set `insights: false` to send nothing.

The step can also be used on its own:

```yaml
- uses: Discount-Runners-io/terraform/insights@v1
  with:
    kind: plan   # plan, state or inventory
```

It needs `id-token: write`, and never fails the job.

## License

MIT
