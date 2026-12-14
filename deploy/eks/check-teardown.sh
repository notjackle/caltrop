#!/usr/bin/env bash
# After `make eks-down`: list anything that still costs money. Exit 1 if something is left.
# Uses the `caltrop` AWS profile and us-east-1, like deploy/eks/cluster.yaml.
set -uo pipefail
P=(--profile "${AWS_PROFILE_NAME:-caltrop}" --region "${AWS_REGION_NAME:-us-east-1}" --output text)
left=0
check() {  # check "<what>" <aws command...>
  local what="$1"; shift
  local out
  out=$(aws "$@" "${P[@]}" 2>&1)
  if [ -n "$(echo "$out" | tr -d '[:space:]')" ]; then
    echo "LEFT OVER  $what:"; echo "$out" | sed 's/^/    /'; left=1
  else
    echo "clean      $what"
  fi
}
check "EKS clusters"            eks list-clusters --query 'clusters[]'
check "CloudFormation stacks"   cloudformation list-stacks --query "StackSummaries[?starts_with(StackName,'eksctl-caltrop') && StackStatus!='DELETE_COMPLETE'].[StackName,StackStatus]"
check "NAT gateways"            ec2 describe-nat-gateways --filter Name=state,Values=pending,available --query 'NatGateways[].NatGatewayId'
check "Elastic IPs"             ec2 describe-addresses --query 'Addresses[].AllocationId'
check "Unattached EBS volumes"  ec2 describe-volumes --filters Name=status,Values=available --query 'Volumes[].VolumeId'
check "Load balancers"          elbv2 describe-load-balancers --query 'LoadBalancers[].LoadBalancerArn'
check "Running instances"       ec2 describe-instances --filters Name=instance-state-name,Values=pending,running --query 'Reservations[].Instances[].InstanceId'
if [ "$left" = 1 ]; then
  echo; echo "Something is still running. Delete it, then run this script again."
else
  echo; echo "Nothing left. Tomorrow: check Cost Explorer, and delete the IAM access key used for the window."
fi
exit "$left"
