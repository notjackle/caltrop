# EKS proof run: runbook

A one-time run of Caltrop on Amazon EKS (Elastic Kubernetes Service), to show that the same Helm
chart works on a real cloud cluster. The window should last **under 2 hours** and cost **about
$0.50**. Steps marked **[you]** need your AWS account, your GitHub account or your Anthropic key;
nothing in this repository runs them for you.

Words used here:
- **eksctl**: the command-line tool that creates and deletes EKS clusters from `cluster.yaml`.
- **GHCR**: GitHub Container Registry, where the two images are published.
- **KEDA**: Kubernetes Event-Driven Autoscaling; scales the workers on queue depth.
- **HPA**: Horizontal Pod Autoscaler, the Kubernetes object KEDA drives.
- **IMDS**: the cloud Instance Metadata Service at `169.254.169.254`; pods must not reach it.

## 0. Before the window (once)

1. **[you]** AWS: an IAM user (Identity and Access Management) with MFA, an access key, and
   `aws configure --profile caltrop` with region `us-east-1`. Set an AWS Budgets alert at $5.
2. **[you]** Install the tools: `brew install awscli eksctl asciinema`.
3. **[you]** Publish the images: push a tag, `git tag v0.1.0 && git push origin v0.1.0`. The
   `images` workflow builds `ghcr.io/<owner>/caltrop-core:v0.1.0` and `caltrop-box:v0.1.0` (arm64).
   Make both packages public in GitHub's package settings, so the cluster can pull them without a
   secret.
4. Set `image.registry: ghcr.io/<owner>` (lower case) in `deploy/helm/caltrop/values-eks.yaml`.

## 1. Create the cluster (15–20 minutes)

```bash
make eks-up                       # eksctl create cluster -f deploy/eks/cluster.yaml --profile caltrop
kubectl get nodes -o wide         # expect 2 nodes, arm64, Amazon Linux 2023, v1.36
```

Check that NetworkPolicy enforcement is on (`enableNetworkPolicy` in the VPC CNI add-on):

```bash
kubectl -n kube-system get ds aws-node -o jsonpath='{.spec.template.spec.containers[*].name}'
# expect aws-node and aws-eks-nodeagent
```

Optional, and worth recording either way: strict mode, which denies a new pod's traffic until its
policies load (by default EKS lets it through for a moment):

```bash
kubectl -n kube-system set env daemonset/aws-node NETWORK_POLICY_ENFORCING_MODE=strict
```

## 2. Install

```bash
helm repo add kedacore https://kedacore.github.io/charts
helm install keda kedacore/keda -n keda --create-namespace --version 2.21.0 --wait
helm install caltrop deploy/helm/caltrop -f deploy/helm/caltrop/values-eks.yaml   # creates the namespaces
make secret                                                     # [you] copies ANTHROPIC_API_KEY from .env
kubectl -n caltrop-system rollout status deploy/llm-gateway --timeout=5m
kubectl get pods -A | grep caltrop                              # everything Running
make budget                                                     # caps from values-eks.yaml: dev $2, eval $5
```

## 3. Prove it, and record everything into `docs/eks-proof/`

Start a recording first: `asciinema rec docs/recordings/eks.cast`.

```bash
mkdir -p docs/eks-proof
kubectl get nodes -o wide                       | tee docs/eks-proof/nodes.txt
kubectl get netpol -A                           | tee docs/eks-proof/netpol.txt
make isolation                                  | tee docs/eks-proof/isolation.txt
scripts/with-api.sh uv run caltrop suite --mode queue --envs inbox,shell,wiki --matrix ci \
                                                | tee docs/eks-proof/suite.txt
for i in 1 2 3 4 5; do
  scripts/with-api.sh uv run caltrop submit --task inbox/vendor-po/A1/s$i \
    --policy llm:claude-haiku-5-5 --bucket eval --wait
done                                            | tee docs/eks-proof/haiku.txt
make burst N=30 POLICY=cheat:1 &                # in a second terminal:
kubectl -n caltrop-system get hpa,deploy -w     | tee docs/eks-proof/hpa.txt
```

Stop the recording when the HPA has gone from 1 to 4 replicas and back. Before committing, remove
the AWS account id from every file in `docs/eks-proof/` (for example with
`sed -i '' 's/[0-9]\{12\}/<account>/g' docs/eks-proof/*`) and check the recording for it too.

Use port-forward only (`scripts/with-api.sh`). Never expose the API with a load balancer.

## 4. Tear down (5–15 minutes), the same day

```bash
make eks-down        # uninstalls both charts, deletes the cluster, then runs check-teardown.sh
```

`deploy/eks/check-teardown.sh` lists anything that still costs money: EKS clusters, leftover
CloudFormation stacks (including `DELETE_FAILED`), NAT gateways, Elastic IPs, unattached disks, load
balancers and running instances. It exits 1 if anything is left.

**[you]** The next day: check Cost Explorer, and delete the IAM access key used for the window.

## If something goes wrong

| Symptom | What to do |
|---|---|
| Pods stuck in `ImagePullBackOff` | The GHCR packages are private, or `image.registry` is wrong |
| Isolation test fails on outbound checks | NetworkPolicy is not enforced: check the add-on configuration from step 1 |
| `eksctl delete` leaves a stack in `DELETE_FAILED` | Delete the stack in the CloudFormation console (usually blocked by a leftover network interface), then rerun `check-teardown.sh` |
| Model runs fail with `upstream_error` | Check the gateway logs (`kubectl -n caltrop-system logs deploy/llm-gateway`); the key Secret must be `anthropic` in `caltrop-system`, with key `ANTHROPIC_API_KEY` |
