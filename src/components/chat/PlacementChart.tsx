import { Card } from "@/components/ui/card";

const PlacementChart = () => {
  return (
    <div className="flex w-full justify-start animate-fade-in-up">
      <Card className="max-w-[90%] p-6 bg-card shadow-card">
        <h3 className="text-sm font-semibold mb-4 text-foreground">
          Placement Statistics
        </h3>
        <p className="text-sm text-muted-foreground">
          Ask about placement policy, eligibility criteria, or TPO information in the chat assistant.
        </p>
      </Card>
    </div>
  );
};

export default PlacementChart;
